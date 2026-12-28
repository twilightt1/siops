"""Fetch and verify the public Parquet inputs used by the RCAEval adapters."""

from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from enum import StrEnum
from functools import partial
from hashlib import sha1, sha256
from http.client import IncompleteRead
from pathlib import Path
from re import fullmatch
from tempfile import TemporaryDirectory
from time import sleep
from typing import Annotated, Final, Literal, TypeVar
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from pydantic import BaseModel, Field, StringConstraints

from siops.benchmark import Count, Digest
from siops.telemetry import Signal
from siops.telemetry.models import TelemetryModel

_REPOSITORY: Final = "phamquiluan/RCAEval"
_HUB = "https://huggingface.co"
DEFAULT_RCAEVAL_REVISION = "8b6c06a7a15bcecdbf70b611a13b789c5925dc17"
RCAEVAL_SOURCE_RECEIPT = "rcaeval-source.json"
RCAEVAL_MARKER = "inject_time.txt"
RCAEVAL_SIGNAL_FILES = tuple(f"{signal.value}.parquet" for signal in Signal)
_SOURCE_FILES = frozenset((RCAEVAL_MARKER, *RCAEVAL_SIGNAL_FILES))
_REVISION_PATTERN = r"[0-9a-f]{40}"
_CASE_PATTERN = r"[a-z0-9][a-z0-9_-]*"
_REQUEST_TIMEOUT = 45
_BLOCK_SIZE = 1024 * 1024
SourceName = Annotated[str, StringConstraints(pattern=rf"^{_CASE_PATTERN}$")]
GitObjectId = Annotated[str, StringConstraints(pattern=rf"^{_REVISION_PATTERN}$")]
T = TypeVar("T")


class RCAEvalDataset(StrEnum):
    RE2_OB = "re2-ob"
    RE2_SS = "re2-ss"
    RE3_SS = "re3-ss"


class DownloadedFile(TelemetryModel):
    size: Count
    sha256: Digest


class RCAEvalSourceReceipt(TelemetryModel):
    """Evaluator-side provenance for a set of verified source files."""

    schema_version: Literal["0.1"] = "0.1"
    repository: Literal["phamquiluan/RCAEval"] = _REPOSITORY
    revision: GitObjectId
    dataset: RCAEvalDataset
    cases: Annotated[dict[SourceName, dict[str, DownloadedFile]], Field(min_length=1)]


class _LFS(BaseModel):
    sha256: Digest
    size: Count


class _HubFile(BaseModel):
    rfilename: str
    blob_id: GitObjectId = Field(alias="blobId")
    size: Count
    lfs: _LFS | None = None


class _HubCatalog(BaseModel):
    id: str
    sha: GitObjectId
    siblings: tuple[_HubFile, ...]


def _retry(operation: Callable[[], T]) -> T:
    for attempt in range(3):
        try:
            return operation()
        except (HTTPError, URLError, TimeoutError, IncompleteRead) as error:
            if isinstance(error, HTTPError) and error.code not in (
                408,
                429,
                500,
                502,
                503,
                504,
            ):
                raise
            if attempt == 2:
                raise
            sleep(2**attempt)
    raise RuntimeError("RCAEval download exhausted its retry attempts")


def _get_catalog(revision: str) -> _HubCatalog:
    url = f"{_HUB}/api/datasets/{_REPOSITORY}/revision/{revision}?blobs=true"
    with urlopen(url, timeout=_REQUEST_TIMEOUT) as response:
        catalog = _HubCatalog.model_validate_json(response.read())
    if (catalog.id, catalog.sha) != (_REPOSITORY, revision):
        raise ValueError("Hugging Face returned unexpected RCAEval repository metadata")
    return catalog


def _select_cases(
    catalog: _HubCatalog, dataset: RCAEvalDataset, limit: int | None
) -> dict[str, dict[str, _HubFile]]:
    prefix = dataset.value.replace("-", "") + "_"
    cases: dict[str, dict[str, _HubFile]] = defaultdict(dict)
    for entry in catalog.siblings:
        case, _, name = entry.rfilename.partition("/")
        if not case.startswith(prefix) or name not in _SOURCE_FILES:
            continue
        if not fullmatch(_CASE_PATTERN, case) or name in cases[case]:
            raise ValueError("unexpected or duplicate RCAEval source path")
        cases[case][name] = entry
    if not cases:
        raise ValueError(f"the pinned source has no {dataset.value} cases")
    selected = {case: cases[case] for case in sorted(cases)[:limit]}
    for case, files in selected.items():
        if not {RCAEVAL_MARKER, "metrics.parquet"} <= files.keys():
            raise ValueError(f"missing required RCAEval input in {case}")
    return selected


def _download_file(
    staging: Path, revision: str, entry: _HubFile
) -> tuple[str, DownloadedFile]:
    url = f"{_HUB}/datasets/{_REPOSITORY}/resolve/{revision}/{entry.rfilename}"
    digest = sha256()
    lfs = entry.lfs
    if lfs is not None and lfs.size != entry.size:
        raise ValueError(f"inconsistent RCAEval file size for {entry.rfilename}")
    # Plain Git blobs use the Git object ID, including the size in the blob header.
    blob = (
        sha1(f"blob {entry.size}\0".encode(), usedforsecurity=False)
        if lfs is None
        else None
    )
    size = 0
    with (
        urlopen(url, timeout=_REQUEST_TIMEOUT) as response,
        (staging / entry.rfilename).open("wb") as output,
    ):
        while chunk := response.read(_BLOCK_SIZE):
            size += len(chunk)
            if size > entry.size:
                raise ValueError(
                    f"download exceeded expected size for {entry.rfilename}"
                )
            digest.update(chunk)
            if blob is not None:
                blob.update(chunk)
            output.write(chunk)
    if size != entry.size:
        raise IncompleteRead(b"", entry.size - size)
    checksum = digest.hexdigest()
    expected = lfs.sha256 if lfs is not None else entry.blob_id
    actual = blob.hexdigest() if blob is not None else checksum
    if expected != actual:
        raise ValueError(f"RCAEval checksum mismatch for {entry.rfilename}")
    return entry.rfilename, DownloadedFile(size=size, sha256=checksum)


def _download_with_retry(
    staging: Path, revision: str, entry: _HubFile
) -> tuple[str, DownloadedFile]:
    try:
        return _retry(partial(_download_file, staging, revision, entry))
    except IncompleteRead as error:
        raise ValueError(
            f"incomplete RCAEval download for {entry.rfilename}"
        ) from error


def fetch_rcaeval_source(
    output: Path,
    *,
    dataset: RCAEvalDataset,
    revision: str = DEFAULT_RCAEVAL_REVISION,
    limit: int | None = None,
    jobs: int = 4,
) -> RCAEvalSourceReceipt:
    """Download one pinned RCAEval cohort into a new evaluator-side directory."""
    if not fullmatch(_REVISION_PATTERN, revision):
        raise ValueError("RCAEval revision must be a full lowercase Git commit SHA")
    if jobs < 1 or (limit is not None and limit < 1):
        raise ValueError("jobs and limit must be positive")
    output = output.parent.resolve(strict=True) / output.name
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)

    try:
        catalog = _retry(partial(_get_catalog, revision))
    except IncompleteRead as error:
        raise ValueError("incomplete RCAEval metadata response") from error
    cases = _select_cases(catalog, dataset, limit)
    entries = [entry for files in cases.values() for entry in files.values()]
    with TemporaryDirectory(
        prefix=".rcaeval-download-", dir=output.parent
    ) as temporary:
        staging = Path(temporary) / "source"
        staging.mkdir()
        for case in cases:
            (staging / case).mkdir()
        download = partial(_download_with_retry, staging, revision)
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            verified = dict(pool.map(download, entries))
        receipt = RCAEvalSourceReceipt(
            revision=revision,
            dataset=dataset,
            cases={
                case: {name: verified[files[name].rfilename] for name in sorted(files)}
                for case, files in cases.items()
            },
        )
        (staging / RCAEVAL_SOURCE_RECEIPT).write_text(
            receipt.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
        if output.exists() or output.is_symlink():
            raise FileExistsError(output)
        staging.rename(output)
    return receipt
