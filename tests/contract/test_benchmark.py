import json
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from typer.testing import CliRunner

from siops.agent.investigation import InvestigationReport
from siops.agent.scheduling import QueryCell, SchedulingContext
from siops.benchmark import BenchmarkManifest
from siops.benchmark_replay import predict_benchmark
from siops.cli import app
from siops.telemetry import Incident, MetricPoint, ServiceId, Signal
from siops.telemetry.bundle import write_incident_bundle
from siops.telemetry.missing import MaskMode, sample_missing_cells


@pytest.fixture
def benchmark_bundles(tmp_path: Path) -> Path:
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
    return bundles


def test_replay_then_score_uses_separate_inputs_and_keeps_pairs(
    tmp_path: Path, benchmark_bundles: Path
) -> None:
    inventory = ServiceId(name="inventory", namespace="shop")
    bundles = benchmark_bundles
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
    assert summary["run"]["cases"] == 1 and summary["run"]["queries"] == 1
    assert [condition["name"] for condition in summary["run"]["conditions"]] == [
        "full",
        "hidden",
    ]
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


def test_verify_benchmark_checks_agent_artifacts_without_labels(
    tmp_path: Path, benchmark_bundles: Path
) -> None:
    manifest = BenchmarkManifest.model_validate(
        {
            "cases": [{"id": "case-001"}],
            "conditions": [{"name": "full"}],
            "arms": [
                {
                    "name": "prioritized",
                    "mode": "agent",
                    "priorities": [
                        ServiceId(name="inventory", namespace="shop").model_dump()
                    ],
                },
                {"name": "snapshot", "mode": "snapshot"},
            ],
            "queries": 1,
        }
    )
    run = tmp_path / "run"
    ledger = predict_benchmark(manifest, benchmark_bundles, run)
    agent, _ = ledger.predictions
    assert isinstance(agent.report, InvestigationReport)
    (call,) = agent.report.calls
    assert call.evidence is not None
    assert agent.report.candidates
    evidence = run / "evidence" / "case-001" / "full" / "0"
    directory = evidence / "prioritized"
    artifact = directory / f"{call.evidence.artifact_id}.json"

    runner = CliRunner()
    args = ["benchmark", "verify", str(run)]
    verified = runner.invoke(app, args)
    assert verified.exit_code == 0, verified.output
    assert json.loads(verified.stdout) == {
        "status": "verified",
        "agent_predictions": 1,
        "snapshot_predictions": 1,
        "queries": 1,
        "verified_queries": 1,
        "issues": [],
    }

    ledger_path = run / "predictions.json"
    original_ledger = ledger_path.read_bytes()
    for cost in ({"ok": 0, "unavailable": 1}, {"late": 1}):
        changed = json.loads(original_ledger)
        changed["predictions"][0]["cost"].update(cost)
        ledger_path.write_text(json.dumps(changed), encoding="utf-8")
        failed = runner.invoke(app, args)
        assert failed.exit_code == 1
        assert "invalid benchmark prediction ledger" in failed.stderr
    ledger_path.write_bytes(original_ledger)

    original = artifact.read_bytes()
    artifact.write_text("{}", encoding="utf-8")
    failed = runner.invoke(app, args)
    assert failed.exit_code == 1
    issues = json.loads(failed.stdout)["issues"]
    assert [(issue["reason"], issue["arm"]) for issue in issues] == [
        ("invalid", "prioritized"),
        ("unsupported_candidate", "prioritized"),
    ]
    assert all(issue["artifact_id"] == call.evidence.artifact_id for issue in issues)

    artifact.write_bytes(original)
    evidence.rename(run / "moved")
    evidence.symlink_to(run / "moved", target_is_directory=True)
    failed = runner.invoke(app, args)
    assert failed.exit_code == 1
    details = json.loads(failed.stdout)
    assert details["verified_queries"] == 0
    assert details["issues"][0]["reason"] == "missing"


def test_query_budget_overrides_preserve_mask_and_enforce_caps(
    tmp_path: Path, benchmark_bundles: Path
) -> None:
    mask = {"mask_percent": 50, "seeds": [11, 22], "mask_mode": "service-clustered"}
    manifest = {
        "cases": [{"id": "case-001"}],
        "conditions": [
            {"name": "inherited", **mask},
            {"name": "zero", **mask, "queries": 0},
            {"name": "wide", **mask, "queries": 2},
        ],
        "arms": [
            {"name": "fixed", "mode": "agent"},
            {"name": "snapshot", "mode": "snapshot"},
        ],
        "queries": 1,
    }
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps(manifest))
    runner = CliRunner()
    output = tmp_path / "results"
    prediction = runner.invoke(
        app, ["benchmark", "predict", str(spec), str(benchmark_bundles), str(output)]
    )
    assert prediction.exit_code == 0, prediction.output
    path = output / "predictions.json"
    ledger = json.loads(path.read_text())
    assert "queries" not in ledger["manifest"]["conditions"][0]

    by_key = {
        (row["condition"], row["seed"], row["arm"]): row
        for row in ledger["predictions"]
    }
    for seed in (11, 22):
        (inherited,) = by_key["inherited", seed, "fixed"]["report"]["calls"]
        wide = by_key["wide", seed, "fixed"]["report"]["calls"]
        assert len(wide) == 2
        identities = [ServiceId.model_validate(call["service"]) for call in wide]
        masked = set(
            sample_missing_cells(
                identities,
                incident_id="case-001",
                seed=seed,
                percent=50,
                mode=MaskMode.SERVICE_CLUSTERED,
            )
        )
        for call, service in zip(wide, identities, strict=True):
            assert call["status"] == (
                "unavailable" if (service, Signal.METRICS) in masked else "ok"
            )
        for field in ("signal", "service", "window", "status", "evidence"):
            assert wide[0][field] == inherited[field]
        zero = by_key["zero", seed, "fixed"]
        assert zero["report"]["calls"] == [] and zero["report"]["abstained"]
        assert all(count == 0 for count in zero["cost"].values())
        assert (
            by_key["zero", seed, "snapshot"]["cost"]
            == by_key["wide", seed, "snapshot"]["cost"]
        )

    labels = tmp_path / "labels.json"
    labels.write_text(
        '{"cases":[{"id":"case-001","services":[{"name":"inventory","namespace":"shop"}]}]}'
    )
    score_args = ["benchmark", "score", str(path), str(labels)]
    score = runner.invoke(app, score_args)
    assert score.exit_code == 0, score.output
    scores = tmp_path / "scores.json"
    scores.write_text(score.stdout)
    report = tmp_path / "report.html"
    result = runner.invoke(app, ["benchmark", "report", str(scores), str(report)])
    assert result.exit_code == 0, result.output
    html = report.read_text()
    assert "<dt>Mask mode</dt><dd>service-clustered</dd>" in html
    for budget in (0, 1, 2):
        assert f"<dt>Agent query budget</dt><dd>{budget}</dd>" in html

    ledger["manifest"]["conditions"][2]["queries"] = 1
    path.write_text(json.dumps(ledger))
    invalid = runner.invoke(app, score_args)
    assert invalid.exit_code == 1 and "invalid agent report" in invalid.stderr


def test_delayed_benchmark_and_cli_share_the_same_reader_clock(
    tmp_path: Path, benchmark_bundles: Path
) -> None:
    manifest = {
        "cases": [{"id": "case-001"}],
        "conditions": [
            {"name": "full"},
            {"name": "delayed", "delay_seconds": {"metrics": 12}},
        ],
        "arms": [{"name": "fixed", "mode": "agent", "priorities": ["inventory"]}],
        "window_seconds": 12,
        "queries": 1,
    }
    runner = CliRunner()
    spec = tmp_path / "manifest.json"
    spec.write_text(json.dumps(manifest))
    output = tmp_path / "results"
    result = runner.invoke(
        app, ["benchmark", "predict", str(spec), str(benchmark_bundles), str(output)]
    )
    assert result.exit_code == 0, result.output
    ledger_file = output / "predictions.json"
    before, after = json.loads(ledger_file.read_text())["predictions"]
    assert before["report"]["candidates"][0]["service"]["name"] == "inventory"
    assert after["report"]["abstained"]
    assert after["cost"]["records"] == 12 and before["cost"]["records"] == 24
    assert (
        before["report"]["calls"][0]["window"] == after["report"]["calls"][0]["window"]
    )
    replay_args = [
        "agent",
        str(benchmark_bundles / "case-001"),
        "--window-seconds",
        "12",
        "--prioritize-service",
        "inventory",
        "--queries",
        "1",
        "--delay",
        "metrics=12",
        "--evidence-dir",
        str(tmp_path / "agent"),
    ]
    result = runner.invoke(app, replay_args)
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["calls"][0]["evidence"] == after["report"]["calls"][0]["evidence"]
    assert report["incident"] == after["report"]["incident"]
    invalid = runner.invoke(app, [*replay_args, "--delay", "metrics=0"])
    assert invalid.exit_code == 2

    labels = tmp_path / "labels.json"
    labels.write_text(
        '{"cases":[{"id":"case-001","services":[{"name":"inventory","namespace":"shop"}]}]}'
    )
    score = runner.invoke(app, ["benchmark", "score", str(ledger_file), str(labels)])
    assert score.exit_code == 0, score.output
    scores = tmp_path / "scores.json"
    scores.write_text(score.stdout)
    html = tmp_path / "report.html"
    rendered = runner.invoke(app, ["benchmark", "report", str(scores), str(html)])
    assert rendered.exit_code == 0, rendered.output
    assert "<dt>Simulated arrival delay</dt><dd>metrics 12 s</dd>" in html.read_text()


def test_replay_shares_exploration_prefix_before_adaptive_followup(
    tmp_path: Path, benchmark_bundles: Path
) -> None:
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                "cases": [{"id": "case-001"}],
                "conditions": [
                    {"name": "full"},
                    {"name": "hidden", "mask_percent": 100},
                ],
                "arms": [
                    {
                        "name": policy,
                        "mode": "agent",
                        "policy": policy,
                        "explore_services": 2,
                    }
                    for policy in ("fixed", "adaptive")
                ],
                "queries": 3,
            }
        )
    )
    output = tmp_path / "predictions"
    result = CliRunner().invoke(
        app, ["benchmark", "predict", str(spec), str(benchmark_bundles), str(output)]
    )
    assert result.exit_code == 0, result.output
    ledger = json.loads((output / "predictions.json").read_text())
    reports = [row["report"] for row in ledger["predictions"]]
    planned = [
        [(call["service"]["name"], call["signal"]) for call in report["calls"]]
        for report in reports
    ]
    prefix = [("checkout", "metrics"), ("inventory", "metrics")]
    fixed = prefix + [("checkout", "logs")]
    adaptive = prefix + [("inventory", "logs")]
    assert planned == [fixed, adaptive, fixed, fixed]
    assert all(report["explore_services"] == 2 for report in reports)
    assert {call["status"] for report in reports[2:] for call in report["calls"]} == {
        "unavailable"
    }


def test_custom_scheduler_is_isolated_and_scoped_to_unasked_queries(
    tmp_path: Path, benchmark_bundles: Path
) -> None:
    contexts: list[SchedulingContext] = []
    instances = 0

    class Scheduler:
        name = "after-prefix"

        def __init__(self) -> None:
            nonlocal instances
            instances += 1
            self.first = True

        def choose(self, context: SchedulingContext) -> QueryCell | None:
            contexts.append(context)
            if not self.first:
                return None
            self.first = False
            return next(
                cell
                for cell in context.remaining_cells
                if cell.signal == Signal.LOGS and cell.service.name == "inventory"
            )

    manifest = BenchmarkManifest.model_validate(
        {
            "cases": [{"id": "case-001"}],
            "conditions": [
                {"name": "full"},
                {"name": "masked", "mask_percent": 100},
                {"name": "delayed", "delay_seconds": {"metrics": 15}},
            ],
            "arms": [
                {
                    "name": "policy",
                    "mode": "agent",
                    "scheduler": Scheduler.name,
                    "explore_services": 2,
                }
            ],
            "queries": 4,
        }
    )
    output = tmp_path / "custom"
    with pytest.raises(ValueError, match="unregistered query scheduler"):
        predict_benchmark(manifest, benchmark_bundles, output)
    assert not output.exists()
    result = predict_benchmark(
        manifest, benchmark_bundles, output, schedulers={Scheduler.name: Scheduler}
    )

    assert instances == 3
    assert [ctx.remaining_queries for ctx in contexts] == [2, 1, 2, 1, 2, 1]
    for context in contexts:
        assert context.incident_id == "case-001"
        attempted = {QueryCell(call.service, call.signal) for call in context.calls}
        assert attempted.isdisjoint(context.remaining_cells)
    assert {service.name for service in contexts[0].scores} == {"inventory"}
    assert not contexts[2].scores
    full, after_followup, masked, _, delayed, _ = contexts
    assert full.reference is not None and full.incident is not None
    assert full.reference.end == full.incident.start
    assert len(full.observations) == 2 and len(after_followup.observations) == 3
    assert all(
        (item.records, item.reference_records, item.incident_records) == (30, 15, 15)
        and item.latest_at is not None
        and full.incident.contains(item.latest_at)
        and not item.truncated
        for item in full.observations.values()
    )
    assert all(
        not item.records and item.latest_at is None
        for item in masked.observations.values()
    )
    assert all(
        (item.records, item.reference_records, item.incident_records) == (15, 15, 0)
        and item.latest_at is not None
        and full.reference.contains(item.latest_at)
        and not item.truncated
        for item in delayed.observations.values()
    )
    assert all(call.status == "ok" for call in delayed.calls)
    for row in result.predictions:
        report = row.report
        assert isinstance(report, InvestigationReport)
        assert report.scheduler == Scheduler.name
        assert row.cost.queries == 4
        assert [call.signal for call in report.calls] == [
            Signal.METRICS,
            Signal.METRICS,
            Signal.LOGS,
            Signal.LOGS,
        ]
        assert [call.service.name for call in report.calls] == [
            "checkout",
            "inventory",
            "inventory",
            "checkout",
        ]
    assert "EVALUATOR-CANARY" not in (output / "predictions.json").read_text()

    class InvalidScheduler:
        name = Scheduler.name

        def choose(self, context: SchedulingContext) -> QueryCell:
            first = context.calls[0]
            return QueryCell(first.service, first.signal)

    invalid = tmp_path / "invalid"
    with pytest.raises(ValueError, match="outside the remaining query plan"):
        predict_benchmark(
            manifest,
            benchmark_bundles,
            invalid,
            schedulers={InvalidScheduler.name: InvalidScheduler},
        )
    assert not invalid.exists()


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


def test_model_benchmark_scores_the_grounded_conclusion_and_pins_its_source(
    tmp_path: Path, benchmark_bundles: Path
) -> None:
    requests = []
    digest = "d" * 64
    inventory = ServiceId(name="inventory", namespace="shop")
    mode = "stable"
    inventories = 0

    class Ollama(BaseHTTPRequestHandler):
        def _reply(self, payload: object) -> None:
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            nonlocal inventories
            assert self.path == "/api/tags"
            inventories += 1
            revision = (
                "e" * 64 if mode == "change-after-first" and inventories > 1 else digest
            )
            self._reply(
                {
                    "models": [
                        {
                            "name": "fixture:latest",
                            "size": 128 * 1024**2,
                            "digest": revision,
                        }
                    ]
                }
            )

        def do_POST(self) -> None:
            assert self.path == "/api/chat"
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            prompt = json.loads(payload["messages"][1]["content"])
            requests.append((payload["model"], payload["options"], prompt))
            decision = (
                {"candidate": "s2", "evidence": ["e2"]}
                if "detector_candidates" in prompt
                else {"candidate": "s1", "evidence": ["e2"]}
            )
            self._reply(
                {
                    "message": {"content": json.dumps(decision)},
                    "prompt_eval_count": 200,
                    "eval_count": 12,
                }
            )

    settings = {
        "cases": [{"id": "case-001"}],
        "conditions": [{"name": "full"}],
        "arms": [
            {"name": "fixed", "mode": "agent"},
            {
                "name": "llm-only",
                "mode": "agent",
                "log_contains": None,
                "reasoner": {"mode": "llm-only", "model": "fixture"},
            },
            {
                "name": "hybrid",
                "mode": "agent",
                "policy": "adaptive",
                "explore_services": 2,
                "reasoner": {"mode": "hybrid", "model": "fixture"},
            },
        ],
        "queries": 2,
    }
    spec = tmp_path / "model-benchmark.json"
    spec.write_text(json.dumps(settings))
    runner = CliRunner()
    output = tmp_path / "results"
    rejected = tmp_path / "changed-model"
    with ThreadingHTTPServer(("127.0.0.1", 0), Ollama) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        worker.start()
        try:
            args = ["benchmark", "predict", str(spec), str(benchmark_bundles)]
            port = ["--ollama-port", str(server.server_port)]
            result = runner.invoke(app, [*args, str(output), *port])
            assert result.exit_code == 0, result.output
            mode, inventories = "change-after-first", 0
            settings["arms"] = [
                {
                    "name": "hybrid",
                    "mode": "agent",
                    "reasoner": {
                        "mode": "hybrid",
                        "model": "fixture",
                        "expected_digest": digest,
                    },
                }
            ]
            spec.write_text(json.dumps(settings))
            drift = runner.invoke(app, [*args, str(rejected), *port])
            assert drift.exit_code == 1 and "changed digest" in drift.stderr
            assert not rejected.exists()
        finally:
            server.shutdown()
            worker.join()
    assert len(requests) == 2
    assert "detector_candidates" not in requests[0][2]
    assert "detector_candidates" in requests[1][2]
    assert all(
        name == "fixture:latest"
        and options["num_ctx"] == 4096
        and options["num_predict"] == 128
        and "EVALUATOR-CANARY" not in json.dumps(prompt)
        for name, options, prompt in requests
    )

    path = output / "predictions.json"
    ledger = json.loads(path.read_text())
    assert ledger["local_models"] == {
        arm: {"name": "fixture:latest", "digest": digest}
        for arm in ("llm-only", "hybrid")
    }
    fixed, rejected_claim, hybrid = ledger["predictions"]
    assert rejected_claim["report"]["log_contains"] is None
    assert hybrid["report"]["explore_services"] == 2
    same_artifacts = [call["evidence"] for call in fixed["report"]["calls"]]
    assert same_artifacts == [
        call["evidence"] for call in rejected_claim["report"]["calls"]
    ]
    assert same_artifacts == [call["evidence"] for call in hybrid["report"]["calls"]]
    assert (
        rejected_claim["report"]["candidates"][0]["service"] == inventory.model_dump()
    )
    assert rejected_claim["conclusion"]["outcome"] == "unsupported_citation"
    assert hybrid["conclusion"]["evidence"] == same_artifacts[1:2]

    labels = tmp_path / "model-labels.json"
    labels.write_text(
        json.dumps(
            {"cases": [{"id": "case-001", "services": [inventory.model_dump()]}]}
        )
    )
    result = runner.invoke(app, ["benchmark", "score", str(path), str(labels)])
    assert result.exit_code == 0, result.output
    deterministic, llm_only, model_hybrid = json.loads(result.stdout)["summaries"]
    assert deterministic["top1"] == model_hybrid["top1"] == 1
    assert llm_only["top1"] == llm_only["mrr"] == llm_only["coverage"] == 0
    assert llm_only["model_usage"] == {
        "prompt_tokens": 200,
        "completion_tokens": 12,
        "outcomes": {"unsupported_citation": 1},
    }
    assert model_hybrid["model_usage"]["outcomes"] == {"supported": 1}
