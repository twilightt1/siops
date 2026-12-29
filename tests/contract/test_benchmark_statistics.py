"""Check paired uncertainty and selective accuracy through the scoring CLI."""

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


def test_score_reports_selective_accuracy_and_resamples_groups(tmp_path: Path) -> None:
    ids = ("one", "two", "three")
    seeds = (7, 8)
    arms = ("fixed", "adaptive")
    manifest = BenchmarkManifest(
        cases=tuple(BenchmarkCase(id=case) for case in ids),
        conditions=(ReplayCondition(name="mask", mask_percent=30, seeds=seeds),),
        arms=tuple(AgentArm(name=arm, mode="agent") for arm in arms),
    )
    root = ServiceId(name="inventory")
    wrong = ServiceId(name="checkout")
    other = (ServiceId(name="gateway"), ServiceId(name="log-shipper"))
    # One one-case group gains both seeds. The two-case group loses two of
    # four seeds. Every case has the same weight in the reported point estimate.
    correct_fixed = {("two", 7), ("two", 8), ("three", 7)}
    correct_adaptive = {("one", 7), ("one", 8), ("three", 7)}
    predictions = []
    for arm, hits in zip(arms, (correct_fixed, correct_adaptive), strict=True):
        for case in ids:
            for seed in seeds:
                ranking: tuple[ServiceId, ...]
                if (case, seed) in hits:
                    ranking = (root,)
                elif seed == 7:
                    ranking = (wrong, root)
                else:
                    ranking = (wrong, *other, root)
                report = InvestigationReport(
                    policy=Policy.FIXED,
                    stop_reason=StopReason.BUDGET,
                    abstained=arm == "fixed",
                    calls=(),
                    candidates=tuple(
                        SupportedCandidate(
                            service=service, score=len(ranking) - index, evidence=()
                        )
                        for index, service in enumerate(ranking)
                    ),
                )
                predictions.append(
                    Prediction(
                        case_id=case,
                        condition="mask",
                        arm=arm,
                        seed=seed,
                        elapsed_seconds=0,
                        cost=QueryCost(),
                        report=report,
                    )
                )
    ledger = PredictionLedger(
        siops_version="fixture",
        manifest=manifest,
        bundles={case: {"manifest.json": "a" * 64} for case in ids},
        predictions=tuple(predictions),
    )
    pred_path = tmp_path / "predictions.json"
    pred_path.write_text(ledger.model_dump_json())
    labels = tmp_path / "labels.json"
    labels.write_text(
        json.dumps(
            {"cases": [{"id": case, "services": [root.model_dump()]} for case in ids]}
        )
    )
    assignments = tmp_path / "groups.json"
    entries = [
        {"id": "one", "group": "private-a"},
        {"id": "two", "group": "private-b"},
        {"id": "three", "group": "private-b"},
    ]
    assignments.write_text(json.dumps({"cases": entries}))

    runner = CliRunner()
    base = ["benchmark", "score", str(pred_path), str(labels)]
    args = [
        *base,
        "--groups",
        str(assignments),
        "--bootstrap-resamples",
        "200",
        "--bootstrap-seed",
        "4",
    ]
    scored = runner.invoke(app, args)
    assert scored.exit_code == 0, scored.output
    evaluation = json.loads(scored.stdout)
    fixed, adaptive = evaluation["summaries"]
    assert evaluation["schema_version"] == "0.3"
    assert fixed["top1"] == adaptive["top1"] == 0.5
    assert fixed["top3"] == adaptive["top3"] == 4 / 6
    assert fixed["top5"] == adaptive["top5"] == 1
    assert fixed["coverage"] == fixed["operational_top1"] == 0
    assert fixed["selective_accuracy"] is None
    assert adaptive["coverage"] == 1
    assert adaptive["selective_accuracy"] == adaptive["operational_top1"] == 0.5
    (comparison,) = evaluation["comparisons"]
    assert comparison["delta_top1"] == 0
    assert comparison["correct_to_incorrect"] == comparison["incorrect_to_correct"] == 2
    assert comparison["top1_interval_95"] == {
        "lower": -0.5,
        "upper": 1.0,
        "groups": 2,
        "cases": 3,
        "resamples": 200,
        "seed": 4,
        "leave_one_group_out_min": -0.5,
        "leave_one_group_out_max": 1.0,
    }
    assert "private-a" not in scored.stdout and "private-b" not in scored.stdout

    scores = tmp_path / "scores.json"
    page = tmp_path / "report.html"
    scores.write_text(scored.stdout)
    rendered = runner.invoke(app, ["benchmark", "report", str(scores), str(page)])
    assert rendered.exit_code == 0, rendered.output
    html = page.read_text()
    assert '<section id="condition-mask">' in html
    assert "Top-3" in html and "Top-5" in html
    assert "95% interval" in html and "2 groups" in html
    assert "[-50.0, +100.0] pp" in html
    assert "private-a" not in html and "private-b" not in html
    assert "inventory" not in html
    assert "Content-Security-Policy" in html
    assert (
        runner.invoke(app, ["benchmark", "report", str(scores), str(page)]).exit_code
        == 1
    )
    assert page.read_text() == html

    assignments.write_text(json.dumps({"cases": entries[::-1]}))
    assert runner.invoke(app, args).stdout == scored.stdout
    no_groups = runner.invoke(app, base)
    assert no_groups.exit_code == 0, no_groups.output
    assert json.loads(no_groups.stdout)["comparisons"][0]["top1_interval_95"] is None

    assignments.write_text(json.dumps({"cases": entries[:2]}))
    missing = runner.invoke(app, args)
    assert missing.exit_code == 1 and "exactly one entry" in missing.stderr
