"""Verify pinned downloads and receipt checks without a live data dependency."""

import json
from email.message import Message
from hashlib import sha1, sha256
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest
from typer.testing import CliRunner

from siops import benchmark_rcaeval_source
from siops.cli import app


def _fixture_metric_bytes() -> bytes:
    marker = 1_767_225_660
    with pa.BufferOutputStream() as sink:
        pq.write_table(
            pa.table(
                {
                    "time": list(range(marker - 8, marker + 8)),
                    "checkoutservice_cpu": [1.0] * 8 + [30.0] * 8,
                }
            ),
            sink,
        )
        return bytes(sink.getvalue().to_pybytes())


def test_fetch_and_prepare_verifies_pinned_case_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = "re2ob_checkoutservice_cpu_1"
    revision = "b" * 40
    files = {
        f"{case}/inject_time.txt": b"1767225660",
        f"{case}/metrics.parquet": _fixture_metric_bytes(),
        "re2ob_checkoutservice_cpu_2/inject_time.txt": b"1767225660",
        "re2tt_ts-train-service_cpu_1/inject_time.txt": b"1767225660",
    }
    metrics = f"{case}/metrics.parquet"
    entries = []
    for name, data in files.items():
        blob = sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False)
        entry = {"rfilename": name, "blobId": blob.hexdigest(), "size": len(data)}
        if name.endswith(".parquet"):
            entry["lfs"] = {"sha256": sha256(data).hexdigest(), "size": len(data)}
        entries.append(entry)
    catalog = json.dumps(
        {"id": "phamquiluan/RCAEval", "sha": revision, "siblings": entries}
    ).encode()
    requests = []
    transient = True
    corrupt = False

    def opened(url: str, *, timeout: int) -> BytesIO:
        nonlocal transient
        requests.append(url)
        if url.endswith(f"/revision/{revision}?blobs=true"):
            return BytesIO(catalog)
        name = url.split(f"/resolve/{revision}/", 1)[1]
        if transient and name == metrics:
            transient = False
            raise HTTPError(url, 503, "try later", Message(), None)
        payload = files[name]
        if corrupt and name == metrics:
            payload = b"x" + payload[1:]
        return BytesIO(payload)

    monkeypatch.setattr(benchmark_rcaeval_source, "urlopen", opened)
    monkeypatch.setattr(benchmark_rcaeval_source, "sleep", lambda _: None)
    runner = CliRunner()
    output = tmp_path / "source"
    flags = [
        "--dataset",
        "re2-ob",
        "--limit",
        "1",
        "--jobs",
        "2",
        "--revision",
        revision,
    ]
    fetched = runner.invoke(app, ["benchmark", "fetch-rcaeval", str(output), *flags])
    assert fetched.exit_code == 0, fetched.output
    assert len(requests) == 4 and requests[0].endswith(
        f"/revision/{revision}?blobs=true"
    )
    assert not any("re2tt_" in uri or "cpu_2/" in uri for uri in requests)
    receipt_path = output / benchmark_rcaeval_source.RCAEVAL_SOURCE_RECEIPT
    receipt = json.loads(receipt_path.read_text())
    assert receipt["revision"] == revision and set(receipt["cases"]) == {case}
    assert (
        receipt["cases"][case]["metrics.parquet"]["sha256"]
        == sha256(files[metrics]).hexdigest()
    )
    prepared = tmp_path / "prepared"
    result = runner.invoke(
        app,
        [
            "benchmark",
            "prepare-rcaeval",
            str(output),
            str(prepared),
            "--dataset",
            "re2-ob",
            "--window-seconds",
            "8",
        ],
    )
    assert result.exit_code == 0, result.output
    assert (
        prepared / "evaluator" / receipt_path.name
    ).read_bytes() == receipt_path.read_bytes()
    assert case not in (prepared / "benchmark.json").read_text()
    assert not tuple((prepared / "bundles").rglob(receipt_path.name))

    (output / metrics).write_bytes(b"changed")
    rejected = tmp_path / "changed-source"
    result = runner.invoke(
        app,
        [
            "benchmark",
            "prepare-rcaeval",
            str(output),
            str(rejected),
            "--dataset",
            "re2-ob",
        ],
    )
    assert result.exit_code == 1 and "source receipt" in result.stderr
    assert not rejected.exists()

    corrupt = True
    result = runner.invoke(app, ["benchmark", "fetch-rcaeval", str(rejected), *flags])
    assert result.exit_code == 1 and "checksum mismatch" in result.stderr
    assert not rejected.exists() and not list(tmp_path.glob(".rcaeval-download-*"))
