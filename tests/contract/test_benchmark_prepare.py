"""Exercise the CLI from RCAEval inputs to an independently scored benchmark."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest
from typer.testing import CliRunner

from siops.cli import app
from siops.telemetry import Signal
from siops.telemetry.replay import ReplayReader

EVENT = 1_705_354_566


@pytest.mark.parametrize(
    ("dataset", "case_name", "target"),
    (
        ("re2-ob", "re2ob_checkoutservice_cpu_1", "checkoutservice"),
        ("re2-ss", "re2ss_carts_mem_2", "carts"),
        ("re3-ss", "re3ss_carts_f3_2", "carts"),
    ),
)
def test_prepare_rcaeval_can_be_replayed_and_scored_without_the_source(
    tmp_path: Path, dataset: str, case_name: str, target: str
) -> None:
    source = tmp_path / "labeled"
    case_directory = source / case_name
    case_directory.mkdir(parents=True)
    marker = case_directory / "inject_time.txt"
    marker.write_text(f"{EVENT}\n")
    (case_directory / "root_cause.txt").write_text("ROOT-CAUSE-ANNOTATION")
    pq.write_table(
        pa.table(
            {
                "time": list(range(EVENT - 9, EVENT + 9)),
                f"{target}_cpu": [1.0] * 9 + [50.0] * 9,
                "frontend_cpu": [1.0] * 18,
            }
        ),
        case_directory / "metrics.parquet",
    )
    runner = CliRunner()
    output = tmp_path / "prepared"
    command = ["benchmark", "prepare-rcaeval", str(source)]
    options = ["--dataset", dataset, "--window-seconds", "8"]
    prepared = runner.invoke(app, [*command, str(output), *options])
    assert prepared.exit_code == 0, prepared.output
    manifest_path = output / "benchmark.json"
    public = manifest_path.read_text()
    assert case_name not in public
    manifest = json.loads(public)
    assert {r["name"] for r in manifest["conditions"]} == {"full", "mask30"}
    assert manifest["queries"] == 5
    (entry,) = manifest["cases"]
    ident = entry["id"]
    assert ident.startswith("case-") and case_name not in ident
    onset = datetime.fromtimestamp(EVENT, UTC)
    assert datetime.fromisoformat(entry["incident_at"]) == onset
    bundles = output / "bundles"
    bundle = bundles / ident
    assert {path.name for path in bundle.iterdir()} == {
        "metrics.parquet",
        "services.parquet",
        "manifest.json",
    }
    reader = ReplayReader.from_bundle(bundle)
    assert reader.incident.source == f"rcaeval/{dataset}"
    assert reader.incident.available_signals == (Signal.METRICS,)
    assert reader.incident.observation_start == onset - timedelta(seconds=8)
    assert reader.incident.observation_end == onset + timedelta(seconds=8)

    evaluator = output / "evaluator"
    labels = json.loads((evaluator / "labels.json").read_text())
    assert labels["cases"][0]["services"][0]["name"] == target
    case_map = evaluator / "case-map.json"
    index = json.loads(case_map.read_text())
    assert index["cases"][0]["source"] == case_name
    assert set(index["cases"][0]["files"]) == {"inject_time.txt", "metrics.parquet"}

    if dataset == "re2-ob":
        repeat = tmp_path / "repeat"
        replayed = runner.invoke(
            app, [*command, str(repeat), *options, "--case-map", str(case_map)]
        )
        assert replayed.exit_code == 0, replayed.output
        assert (repeat / "benchmark.json").read_bytes() == manifest_path.read_bytes()
        assert (repeat / "bundles" / ident / "metrics.parquet").read_bytes() == (
            bundle / "metrics.parquet"
        ).read_bytes()
        marker.write_text(f"{EVENT + 1}\n")
        invalid = tmp_path / "invalid"
        drift = runner.invoke(
            app, [*command, str(invalid), *options, "--case-map", str(case_map)]
        )
        assert drift.exit_code == 1 and "inputs differ" in drift.stderr
        assert not invalid.exists()

    source.rename(tmp_path / "offline-archive")
    predictions = tmp_path / "predictions"
    replay = runner.invoke(
        app,
        ["benchmark", "predict", str(manifest_path), str(bundles), str(predictions)],
    )
    assert replay.exit_code == 0, replay.output
    ledger = predictions / "predictions.json"
    content = ledger.read_text()
    assert case_name not in content and "ROOT-CAUSE-ANNOTATION" not in content
    scored = runner.invoke(
        app, ["benchmark", "score", str(ledger), str(evaluator / "labels.json")]
    )
    assert scored.exit_code == 0, scored.output
    summaries = json.loads(scored.stdout)["summaries"]
    assert sum(row["observations"] for row in summaries) == 4
    assert [row["top1"] for row in summaries if row["condition"] == "full"] == [1, 1]
