"""Prepare a blind SIOps benchmark from extracted RCAEval Parquet cases."""

from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from functools import partial
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal, Self
from uuid import uuid4

from pydantic import Field, StringConstraints, model_validator

from siops.agent.investigation import Policy
from siops.benchmark import (
    AgentArm,
    BenchmarkCase,
    BenchmarkLabel,
    BenchmarkLabels,
    BenchmarkManifest,
    Digest,
    Identifier,
    ReplayCondition,
)
from siops.telemetry import Signal, TimeWindow
from siops.telemetry.models import TelemetryModel

_SIGNALS = tuple(f"{signal.value}.parquet" for signal in Signal)
_MARKER = "inject_time.txt"
SourceName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]*$")]


class RCAEvalDataset(StrEnum):
    RE2_OB = "re2-ob"
    RE2_SS = "re2-ss"
    RE3_SS = "re3-ss"


class RCAEvalSourceCase(TelemetryModel):
    id: Identifier
    source: SourceName
    files: dict[str, Digest]

    @model_validator(mode="after")
    def _check_files(self) -> Self:
        if _MARKER not in self.files or not any(
            name in self.files for name in _SIGNALS
        ):
            raise ValueError(
                "a case map needs an event marker and at least one telemetry file"
            )
        if self.files.keys() - {_MARKER, *_SIGNALS}:
            raise ValueError("case map contains unexpected source files")
        return self


class RCAEvalCaseMap(TelemetryModel):
    """Evaluator-only mapping for reusing opaque IDs and source fingerprints."""

    schema_version: Literal["0.1"] = "0.1"
    dataset: RCAEvalDataset
    cases: Annotated[tuple[RCAEvalSourceCase, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _check_cases(self) -> Self:
        if len({case.id for case in self.cases}) != len(self.cases) or len(
            {case.source for case in self.cases}
        ) != len(self.cases):
            raise ValueError("case IDs and source directories must both be unique")
        return self


def _source_fingerprints(case_dir: Path) -> dict[str, str]:
    hashes = {}
    for name in (_MARKER, *_SIGNALS):
        path = case_dir / name
        if not path.exists() and not path.is_symlink() and name != _MARKER:
            continue
        if not path.is_file():
            raise ValueError(f"expected an RCAEval source file: {path}")
        with path.open("rb") as stream:
            hashes[name] = file_digest(stream, "sha256").hexdigest()
    return hashes


def _discover(source: Path, dataset: RCAEvalDataset) -> RCAEvalCaseMap:
    prefix = dataset.value.replace("-", "") + "_"
    directories = sorted(
        path for path in source.iterdir() if path.name.startswith(prefix)
    )
    if not directories or any(not path.is_dir() for path in directories):
        raise ValueError(f"expected {dataset.value} case directories in {source}")
    return RCAEvalCaseMap(
        dataset=dataset,
        cases=tuple(
            RCAEvalSourceCase(
                id=f"case-{uuid4().hex}",
                source=path.name,
                files=_source_fingerprints(path),
            )
            for path in directories
        ),
    )


def _prepare_one(
    source: Path,
    bundles: Path,
    dataset: RCAEvalDataset,
    seconds: int,
    case: RCAEvalSourceCase,
) -> tuple[BenchmarkCase, BenchmarkLabel]:
    from siops.adapters.rcaeval import (
        export_re2_ob_bundle,
        export_re2_ss_bundle,
        export_re3_ss_bundle,
        read_re2_ob_ground_truth,
        read_re2_ss_ground_truth,
        read_re3_ss_ground_truth,
    )

    case_dir = source / case.source
    actual = _source_fingerprints(case_dir)
    if actual != case.files:
        raise ValueError(f"RCAEval inputs differ from the case map for {case.source}")
    onset = datetime.fromtimestamp(
        int((case_dir / _MARKER).read_text(encoding="utf-8").strip()), tz=UTC
    )
    half = timedelta(seconds=seconds)
    window = TimeWindow(start=onset - half, end=onset + half)
    destination = bundles / case.id

    if dataset is RCAEvalDataset.RE2_OB:
        truth = read_re2_ob_ground_truth(case_dir, incident_id=case.id)
        export_re2_ob_bundle(
            case_dir, destination, incident_id=case.id, window_seconds=seconds
        )
    elif dataset is RCAEvalDataset.RE2_SS:
        truth = read_re2_ss_ground_truth(case_dir, incident_id=case.id)
        export_re2_ss_bundle(case_dir, destination, incident_id=case.id, window=window)
    else:
        truth = read_re3_ss_ground_truth(case_dir, incident_id=case.id)
        export_re3_ss_bundle(case_dir, destination, incident_id=case.id, window=window)
    if _source_fingerprints(case_dir) != actual:
        raise ValueError(f"RCAEval inputs changed during preparation for {case.source}")
    return (
        BenchmarkCase(id=case.id, incident_at=onset),
        BenchmarkLabel(id=case.id, services=(truth.root_service,)),
    )


def _prepare_many(
    source: Path,
    bundles: Path,
    case_map: RCAEvalCaseMap,
    seconds: int,
    jobs: int,
) -> Iterable[tuple[BenchmarkCase, BenchmarkLabel]]:
    export = partial(_prepare_one, source, bundles, case_map.dataset, seconds)
    # Public ordering must not reproduce the labeled input directory order.
    ordered = sorted(case_map.cases, key=lambda case: case.id)
    if jobs == 1:
        yield from map(export, ordered)
        return
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        yield from pool.map(export, ordered)


def prepare_rcaeval_benchmark(
    source: Path,
    output: Path,
    *,
    dataset: RCAEvalDataset,
    window_seconds: int = 60,
    jobs: int = 1,
    case_map: RCAEvalCaseMap | None = None,
) -> BenchmarkManifest:
    """Publish bundles, a ready-to-run manifest and separate evaluator inputs."""
    if not 1 <= window_seconds <= 315_360_000 or jobs < 1:
        raise ValueError("window_seconds or jobs is out of range")
    source = source.resolve(strict=True)
    output = output.parent.resolve(strict=True) / output.name
    if output.is_relative_to(source):
        raise ValueError("benchmark preparation output must be outside the source root")
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    index = case_map if case_map is not None else _discover(source, dataset)
    if index.dataset != dataset:
        raise ValueError("the case map belongs to a different RCAEval dataset")

    with TemporaryDirectory(prefix=".rcaeval-", dir=output.parent) as work:
        staging = Path(work) / "prepared"
        bundles = staging / "bundles"
        evaluator = staging / "evaluator"
        bundles.mkdir(parents=True)
        evaluator.mkdir()
        cases = []
        labels = []
        for case, label in _prepare_many(source, bundles, index, window_seconds, jobs):
            cases.append(case)
            labels.append(label)
        manifest = BenchmarkManifest(
            cases=tuple(cases),
            conditions=(
                ReplayCondition(name="full"),
                ReplayCondition(name="mask30", mask_percent=30, seeds=(4101,)),
            ),
            arms=(
                AgentArm(name="fixed", mode="agent", policy=Policy.FIXED),
                AgentArm(name="adaptive", mode="agent", policy=Policy.ADAPTIVE),
            ),
            window_seconds=window_seconds,
        )
        for path, document in (
            (staging / "benchmark.json", manifest),
            (evaluator / "labels.json", BenchmarkLabels(cases=tuple(labels))),
            (evaluator / "case-map.json", index),
        ):
            path.write_text(document.model_dump_json(indent=2) + "\n", encoding="utf-8")
        if output.exists() or output.is_symlink():
            raise FileExistsError(output)
        staging.rename(output)
    return manifest
