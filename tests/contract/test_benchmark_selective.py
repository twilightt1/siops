"""Check tied thresholds and native abstention from saved ledgers."""

import json
from pathlib import Path

from typer.testing import CliRunner

from siops.agent.investigation import (
    InvestigationReport,
    Policy,
    StopReason,
    SupportedCandidate,
)
from siops.benchmark import (
    AgentArm,
    BenchmarkCase,
    BenchmarkManifest,
    Prediction,
    PredictionLedger,
    QueryCost,
    ReplayCondition,
)
from siops.cli import app
from siops.telemetry import ServiceId


def test_risk_coverage_preserves_ties_and_native_abstention(tmp_path: Path) -> None:
    root = ServiceId(name="inventory")
    wrong = ServiceId(name="checkout")
    rows = (
        ("correct", ((root, 5.0), (wrong, 2.0)), False),
        ("incorrect", ((wrong, 3.0),), False),
        ("weak", ((root, 1.0),), False),
        ("abstained", ((root, 2.0), (wrong, 2.0)), True),
    )
    manifest = BenchmarkManifest(
        cases=tuple(BenchmarkCase(id=case) for case, _, _ in rows),
        conditions=(ReplayCondition(name="full"),),
        arms=(AgentArm(name="fixed", mode="agent"),),
    )
    ledger = PredictionLedger(
        siops_version="fixture",
        manifest=manifest,
        bundles={case: {"manifest.json": "a" * 64} for case, _, _ in rows},
        predictions=tuple(
            Prediction(
                case_id=case,
                condition="full",
                arm="fixed",
                seed=0,
                elapsed_seconds=0,
                cost=QueryCost(),
                report=InvestigationReport(
                    policy=Policy.FIXED,
                    stop_reason=StopReason.BUDGET,
                    candidates=tuple(
                        SupportedCandidate(service=service, score=score, evidence=())
                        for service, score in candidates
                    ),
                    abstained=abstained,
                    calls=(),
                ),
            )
            for case, candidates, abstained in rows
        ),
    )
    source = tmp_path / "predictions.json"
    source.write_text(ledger.model_dump_json())
    labels = tmp_path / "labels.json"
    labels.write_text(
        json.dumps(
            {
                "cases": [
                    {"id": case, "services": [root.model_dump()]} for case, _, _ in rows
                ]
            }
        )
    )

    runner = CliRunner()
    args = [
        "benchmark",
        "risk-coverage",
        str(source),
        str(labels),
        "--arm",
        "fixed",
        "--condition",
        "full",
    ]
    scored = runner.invoke(app, args)
    assert scored.exit_code == 0, scored.output
    full = json.loads(scored.stdout)
    assert full["cases"] == full["observations"] == 4
    assert [p["min_score_margin"] for p in full["points"]] == [0, 1, 3]
    assert [p["coverage"] for p in full["points"]] == [0.75, 0.75, 0.5]
    assert [p["selective_risk"] for p in full["points"]] == [1 / 3, 1 / 3, 0.5]
    result = runner.invoke(app, [*args, "--threshold", "3", "--threshold", "3.01"])
    assert result.exit_code == 0, result.output
    at_tie, abstained = json.loads(result.stdout)["points"]
    assert at_tie["answered"] == 2 and at_tie["operational_top1"] == 0.25
    assert abstained["answered"] == 0 and abstained["selective_risk"] is None

    invalid = runner.invoke(app, [*args, "--threshold", "nan"])
    assert invalid.exit_code == 1 and "finite and nonnegative" in invalid.stderr
