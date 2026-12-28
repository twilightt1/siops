import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from typer.testing import CliRunner

from siops.cli import app
from siops.telemetry import Incident, MetricPoint, ServiceId, Signal
from siops.telemetry.bundle import write_incident_bundle


def test_replay_then_score_uses_separate_inputs_and_keeps_pairs(tmp_path: Path) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    inventory = ServiceId(name="inventory", namespace="shop")
    checkout = ServiceId(name="checkout", namespace="shop")
    bundles = tmp_path / "bundles"
    bundles.mkdir()
    bundle = write_incident_bundle(
        bundles / "case-001",
        incident=Incident(
            incident_id="case-001",
            observation_start=start,
            observation_end=start + timedelta(seconds=30),
            available_signals=(Signal.METRICS,),
            source="synthetic",
        ),
        services=(checkout, inventory),
        metrics=(
            MetricPoint(
                service=service,
                timestamp=start + timedelta(seconds=second),
                source="synthetic",
                name="latency",
                value=50 if service == inventory and second >= 15 else 1,
            )
            for second in range(30)
            for service in (checkout, inventory)
        ),
    )
    (bundle / "ignored.json").write_text('{"culprit":"EVALUATOR-CANARY"}')
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                "cases": [{"id": "case-001", "incident_at": "2026-01-01T00:00:15Z"}],
                "conditions": [
                    {"name": "full"},
                    {"name": "hidden", "mask_percent": 100, "seeds": [11, 22]},
                ],
                "arms": [
                    {"name": "fixed", "mode": "agent"},
                    {
                        "name": "prioritized",
                        "mode": "agent",
                        "priorities": [inventory.model_dump()],
                    },
                    {"name": "snapshot", "mode": "snapshot", "ranker": "graph"},
                ],
                "window_seconds": 12,
                "queries": 1,
            }
        )
    )
    output = tmp_path / "results"
    runner = CliRunner()
    args = ["benchmark", "predict", str(spec), str(bundles), str(output)]
    prediction = runner.invoke(app, args)
    assert prediction.exit_code == 0, prediction.output
    assert runner.invoke(app, args).exit_code == 1
    path = output / "predictions.json"
    serialized = path.read_text()
    assert "EVALUATOR-CANARY" not in serialized
    ledger = json.loads(serialized)
    assert set(ledger["bundles"]["case-001"]) == {
        "manifest.json",
        "metrics.parquet",
        "services.parquet",
    }
    assert len(ledger["predictions"]) == 9
    report = ledger["predictions"][1]["report"]
    assert report["incident"]["end"] == "2026-01-01T00:00:27Z"
    (call,) = report["calls"]
    evidence = output / "evidence/case-001/full/0/prioritized"
    assert (evidence / f"{call['evidence']['artifact_id']}.json").is_file()

    evaluator = tmp_path / "evaluator.json"
    evaluator.write_text(
        json.dumps(
            {
                "cases": [{"id": "case-001", "services": [inventory.model_dump()]}],
            }
        )
    )
    score_args = ["benchmark", "score", str(path), str(evaluator)]
    scored = runner.invoke(app, score_args)
    assert scored.exit_code == 0, scored.output
    summary = json.loads(scored.stdout)
    fixed, prioritized, snapshot, hidden_fixed, *_ = summary["summaries"]
    assert fixed["top1"] == 0 and prioritized["top1"] == snapshot["top1"] == 1
    assert fixed["queries"] == 1 and snapshot["queries"] == 5
    assert prioritized["cost"]["records"] == 24
    assert hidden_fixed["observations"] == hidden_fixed["cost"]["unavailable"] == 2
    assert hidden_fixed["coverage"] == 0
    first = summary["comparisons"][0]
    assert first["incorrect_to_correct"] == 1 and first["rescued_cases"] == ["case-001"]

    ledger["predictions"].pop()
    path.write_text(json.dumps(ledger))
    invalid = runner.invoke(app, score_args)
    assert invalid.exit_code == 1 and "missing predictions" in invalid.stderr
    path.write_text(serialized)
    evaluator.write_text('{"cases":[{"id":"other","services":[{"name":"inventory"}]}]}')
    invalid = runner.invoke(app, score_args)
    assert invalid.exit_code == 1 and "one entry per benchmark case" in invalid.stderr


def test_reject_manifest_with_label_without_echoing_its_contents(
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "benchmark.json"
    manifest.write_text(
        json.dumps(
            {
                "cases": [{"id": "case-001", "ground_truth": "PRIVATE-LABEL"}],
                "conditions": [{"name": "full"}],
                "arms": [{"name": "fixed", "mode": "agent"}],
            }
        )
    )
    result = CliRunner().invoke(
        app,
        [
            "benchmark",
            "predict",
            str(manifest),
            str(tmp_path / "bundles"),
            str(tmp_path / "out"),
        ],
    )
    assert result.exit_code == 1
    assert "cases.0.ground_truth" in result.stderr
    assert "PRIVATE-LABEL" not in result.output
    assert not (tmp_path / "out").exists()
