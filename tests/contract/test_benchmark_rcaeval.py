"""Verify benchmark exports against the official RCAEval JSONL shape."""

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
from siops.benchmark_prepare import RCAEvalCaseMap, RCAEvalDataset, RCAEvalSourceCase
from siops.cli import app
from siops.telemetry import ServiceId


def test_export_joins_the_exact_case_and_keeps_official_answers(tmp_path: Path) -> None:
    indices = ("opaque-one", "opaque-two")
    inputs = ("re2ss_carts_cpu_1", "re2ss_carts_cpu_2")
    sources = {"inject_time.txt": "b" * 64, "metrics.parquet": "a" * 64}
    case_map = RCAEvalCaseMap(
        dataset=RCAEvalDataset.RE2_SS,
        cases=tuple(
            RCAEvalSourceCase(id=i, source=s, files=sources)
            for i, s in zip(indices, inputs, strict=True)
        ),
    )
    manifest = BenchmarkManifest(
        cases=tuple(BenchmarkCase(id=i) for i in indices),
        conditions=(ReplayCondition(name="mask", mask_percent=30, seeds=(7, 8)),),
        arms=(AgentArm(name="fixed", mode="agent"),),
    )
    candidate = SupportedCandidate(
        service=ServiceId(name="carts-db"), score=0.8, evidence=()
    )
    report = InvestigationReport(
        policy=Policy.FIXED,
        stop_reason=StopReason.BUDGET,
        abstained=False,
        calls=(),
        candidates=(candidate,),
    )
    ledger = PredictionLedger(
        siops_version="fixture",
        manifest=manifest,
        bundles={i: {"manifest.json": "c" * 64} for i in indices},
        predictions=tuple(
            Prediction(
                case_id=i,
                condition="mask",
                seed=seed,
                arm="fixed",
                elapsed_seconds=1.25,
                cost=QueryCost(),
                report=report.model_copy(update={"abstained": seed == 8}),
            )
            for i in indices
            for seed in (7, 8)
        ),
    )
    official = {
        "dataset": "re2-ss",
        "service": "carts",
        "fault": "cpu",
        "indicator": "cpu",
        "answer_in_candidates": True,
        "indicator_in_candidates": True,
        "n_candidate_services": 9,
        "n_candidate_indicators": 27,
    }
    rows = [
        official | {"case_id": "upstream-12", "source": "carts_cpu/2"},
        official | {"case_id": "upstream-31", "source": "carts_cpu/1"},
        official | {"case_id": "upstream-88", "source": "carts_cpu/3"},
    ]
    predictions = tmp_path / "ledger.json"
    predictions.write_text(ledger.model_dump_json())
    case_map_path = tmp_path / "map.json"
    case_map_path.write_text(case_map.model_dump_json())
    answers = tmp_path / "official.jsonl"
    answers.write_text("".join(json.dumps(r) + "\n" for r in rows))

    runner = CliRunner()
    args = [
        "benchmark",
        "export-rcaeval",
        str(predictions),
        str(case_map_path),
        str(answers),
    ]
    options = ["--arm", "fixed", "--condition", "mask"]
    output = tmp_path / "export"

    no_seed = runner.invoke(app, [*args, str(output), *options])
    assert no_seed.exit_code == 1 and "select one seed" in no_seed.stderr
    assert not output.exists()
    result = runner.invoke(app, [*args, str(output), *options, "--seed", "8"])
    assert result.exit_code == 0, result.output
    kept_answers = [
        json.loads(line) for line in (output / "answers.jsonl").read_text().splitlines()
    ]
    assert kept_answers == [rows[1], rows[0]]
    exported = [
        json.loads(line)
        for line in (output / "predictions.jsonl").read_text().splitlines()
    ]
    assert exported == [
        {"case_id": key, "ranks": [], "usage": {"tool_calls": 0, "wall_time_s": 1.25}}
        for key in ("upstream-31", "upstream-12")
    ]
    meta = json.loads((output / "export.json").read_text())
    assert meta["cases"] == 2 and meta["nonempty_rankings"] == 0
    assert (
        runner.invoke(app, [*args, str(output), *options, "--seed", "8"]).exit_code == 1
    )

    raw = tmp_path / "raw"
    result = runner.invoke(
        app, [*args, str(raw), *options, "--seed", "8", "--ranking", "raw"]
    )
    assert result.exit_code == 0, result.output
    assert all(
        json.loads(line)["ranks"] == ["carts-db"]
        for line in (raw / "predictions.jsonl").read_text().splitlines()
    )

    answers.write_text(json.dumps(rows[0]) + "\n")
    wrong = tmp_path / "incomplete"
    result = runner.invoke(app, [*args, str(wrong), *options, "--seed", "7"])
    assert result.exit_code == 1 and "no official RCAEval answer" in result.stderr
    assert not wrong.exists()
