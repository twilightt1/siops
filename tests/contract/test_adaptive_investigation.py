import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from typer import BadParameter
from typer.testing import CliRunner

from siops.agent.evidence import EvidenceStore
from siops.agent.investigation import Investigator, Policy, StopReason
from siops.agent.scheduling import QueryCell, SchedulingContext
from siops.agent.tools import InvestigationTools
from siops.cli import app
from siops.rca.detectors import RobustDetector
from siops.telemetry import (
    Availability,
    Incident,
    LogRecord,
    MetricPoint,
    MetricQuery,
    QueryResult,
    ServiceId,
    Signal,
    TimeWindow,
    TraceSpan,
)
from siops.telemetry.bundle import write_incident_bundle
from siops.telemetry.replay import ReplayReader

START = datetime(2027, 1, 4, 10, tzinfo=UTC)
MIDDLE = START + timedelta(seconds=10)
END = MIDDLE + timedelta(seconds=10)
REFERENCE = TimeWindow(start=START, end=MIDDLE)
INCIDENT = TimeWindow(start=MIDDLE, end=END)
ORDERS = ServiceId(name="orders")
UI = ServiceId(name="ui")


def _bundle(tmp_path: Path, *, log_body: str = "error placing order") -> ReplayReader:
    metrics = [
        MetricPoint(
            service=service,
            source="fixture",
            timestamp=window.start + timedelta(seconds=i),
            name="cpu",
            value=4 if service == ORDERS and window == INCIDENT else 1,
        )
        for service in (ORDERS, UI)
        for window in (REFERENCE, INCIDENT)
        for i in range(8)
    ]
    logs = [
        LogRecord(
            service=ORDERS,
            source="fixture",
            timestamp=MIDDLE,
            body=log_body,
        )
        for _ in range(4)
    ]
    path = write_incident_bundle(
        tmp_path / "ob-agent",
        services=[ORDERS, UI],
        metrics=metrics,
        logs=logs,
        incident=Incident(
            incident_id="ob-agent",
            source="fixture",
            observation_start=START,
            observation_end=END,
            available_signals=(Signal.METRICS, Signal.LOGS),
        ),
    )
    return ReplayReader.from_bundle(path)


def test_adaptive_uses_returned_evidence_to_change_the_next_query(
    tmp_path: Path,
) -> None:
    reader = _bundle(tmp_path)
    adaptive_store = EvidenceStore(tmp_path / "adaptive")
    adaptive = InvestigationTools(
        reader,
        reader.incident,
        [ORDERS, UI],
        adaptive_store,
        max_queries=2,
        timeout_seconds=10,
    )
    fixed = InvestigationTools(
        reader,
        reader.incident,
        [ORDERS, UI],
        EvidenceStore(tmp_path / "fixed"),
        max_queries=2,
        timeout_seconds=10,
    )
    predicted = Investigator().run(
        adaptive, [ORDERS, UI], reference=REFERENCE, incident=INCIDENT
    )
    baseline = Investigator(Policy.FIXED).run(
        fixed, [ORDERS, UI], reference=REFERENCE, incident=INCIDENT
    )
    assert [(row.service, row.signal) for row in predicted.calls] == [
        (ORDERS, Signal.METRICS),
        (ORDERS, Signal.LOGS),
    ]
    assert [(row.service, row.signal) for row in baseline.calls] == [
        (ORDERS, Signal.METRICS),
        (UI, Signal.METRICS),
    ]
    assert not predicted.abstained and predicted.stop_reason is StopReason.BUDGET
    assert (
        predicted.candidates[0].service == ORDERS
        and len(predicted.candidates[0].evidence) == 2
    )
    assert {
        adaptive_store.load(ref)["signal"] for ref in predicted.candidates[0].evidence
    } == {"metrics", "logs"}


def test_scheduler_counts_truncated_responses_without_scoring_them(
    tmp_path: Path,
) -> None:
    reader = _bundle(tmp_path)

    class Scheduler:
        name = "observed-window"

        def choose(self, context: SchedulingContext) -> QueryCell:
            cell = QueryCell(ORDERS, Signal.METRICS)
            result = context.observations[cell]
            assert result.truncated and result.records == result.reference_records == 3
            assert result.incident_records == 0
            assert result.latest_at == START + timedelta(seconds=2)
            assert not context.scores
            return QueryCell(ORDERS, Signal.LOGS)

    tools = InvestigationTools(
        reader,
        reader.incident,
        [ORDERS, UI],
        EvidenceStore(tmp_path / "evidence"),
        max_queries=2,
        timeout_seconds=10,
    )
    report = Investigator(
        Policy.FIXED,
        record_limit=3,
        explore_services=1,
        scheduler=Scheduler(),
    ).run(tools, [ORDERS, UI], reference=REFERENCE, incident=INCIDENT)
    assert [call.signal for call in report.calls] == [Signal.METRICS, Signal.LOGS]
    assert report.abstained


def test_agent_abstains_with_only_masked_data_even_with_a_strong_priority(
    tmp_path: Path,
) -> None:
    reader = _bundle(tmp_path).with_missing_telemetry(seed=4101, percent=100)
    tools = InvestigationTools(
        reader,
        reader.incident,
        [ORDERS, UI],
        EvidenceStore(tmp_path / "evidence"),
        max_queries=2,
        timeout_seconds=10,
    )
    result = Investigator().run(
        tools, [ORDERS, UI], reference=REFERENCE, incident=INCIDENT, priorities={UI: 20}
    )
    assert result.abstained and not result.candidates
    assert result.calls[0].service == UI and len(result.calls) == 2
    assert all(
        row.status == "unavailable" and row.evidence is not None for row in result.calls
    )


def test_coverage_explores_four_services_before_following_up(tmp_path: Path) -> None:
    reader = _bundle(tmp_path)
    services = [ORDERS, UI, *(ServiceId(name=f"z-{i}") for i in range(3))]
    tools = InvestigationTools(
        reader,
        reader.incident,
        services,
        EvidenceStore(tmp_path / "coverage"),
        max_queries=5,
        timeout_seconds=10,
    )
    result = Investigator(Policy.COVERAGE).run(
        tools, services, reference=REFERENCE, incident=INCIDENT
    )
    assert result.explore_services == 4
    assert [call.service for call in result.calls[:4]] == services[:4]
    assert result.calls[4].service == ORDERS and result.calls[4].signal is Signal.LOGS


def test_agent_score_margin_changes_only_abstention(tmp_path: Path) -> None:
    _bundle(tmp_path)
    args = [
        "agent",
        str(tmp_path / "ob-agent"),
        "--policy",
        "adaptive",
        "--queries",
        "2",
    ]
    runner = CliRunner()
    baseline = runner.invoke(app, [*args, "--evidence-dir", str(tmp_path / "baseline")])
    thresholded = runner.invoke(
        app,
        [
            *args,
            "--evidence-dir",
            str(tmp_path / "thresholded"),
            "--min-score-margin",
            "10000",
        ],
    )
    assert baseline.exit_code == thresholded.exit_code == 0, thresholded.output
    before, after = json.loads(baseline.stdout), json.loads(thresholded.stdout)
    assert not before["abstained"] and after["abstained"]
    assert after["min_score_margin"] == 10000
    assert after["candidates"] == before["candidates"]
    assert [c["evidence"] for c in before["calls"]] == [
        c["evidence"] for c in after["calls"]
    ]


@pytest.mark.parametrize(
    ("flags", "substring", "status"),
    [
        ([], "error", "empty"),
        (["--log-contains", "timed out"], "timed out", "ok"),
        (["--all-logs"], None, "ok"),
    ],
)
def test_agent_log_filter_is_audited_and_keeps_the_same_query_budget(
    tmp_path: Path, flags: list[str], substring: str | None, status: str
) -> None:
    _bundle(tmp_path, log_body="reservation timed out")
    evidence = tmp_path / "artifacts"
    run = CliRunner().invoke(
        app,
        [
            "agent",
            str(tmp_path / "ob-agent"),
            "--policy",
            "adaptive",
            "--evidence-dir",
            str(evidence),
            "--queries",
            "2",
            *flags,
        ],
    )
    assert run.exit_code == 0, run.output
    report = json.loads(run.stdout)
    assert report["log_contains"] == substring
    metrics, logs = report["calls"]
    assert metrics["signal"] == "metrics"
    assert logs["signal"] == "logs" and logs["status"] == status
    artifact = json.loads(
        (evidence / f"{logs['evidence']['artifact_id']}.json").read_text()
    )
    assert artifact["query"]["contains"] == substring


def test_agent_cli_defaults_to_fixed_and_persists_artifacts(tmp_path: Path) -> None:
    _bundle(tmp_path)
    evidence = tmp_path / "cli-evidence"
    result = CliRunner().invoke(
        app,
        [
            "agent",
            str(tmp_path / "ob-agent"),
            "--queries",
            "2",
            "--evidence-dir",
            str(evidence),
        ],
    )
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["policy"] == "fixed" and len(report["calls"]) == 2
    assert TimeWindow.model_validate(report["reference"]) == REFERENCE
    assert TimeWindow.model_validate(report["incident"]) == INCIDENT
    assert all(
        (evidence / f"{call['evidence']['artifact_id']}.json").is_file()
        for call in report["calls"]
    )


def test_agent_cli_prioritizes_services_without_changing_candidate_scores(
    tmp_path: Path,
) -> None:
    _bundle(tmp_path)
    evidence = tmp_path / "prioritized"
    command = [
        "agent",
        str(tmp_path / "ob-agent"),
        "--queries",
        "2",
    ]
    runner = CliRunner()
    native = runner.invoke(app, [*command, "--evidence-dir", str(tmp_path / "native")])
    context = runner.invoke(
        app,
        [
            *command,
            "--prioritize-service",
            UI.name,
            "--prioritize-service",
            ORDERS.name,
            "--evidence-dir",
            str(evidence),
        ],
    )
    assert native.exit_code == 0, native.output
    assert context.exit_code == 0, context.output
    report = json.loads(context.stdout)
    assert [call["service"]["name"] for call in report["calls"]] == [
        UI.name,
        ORDERS.name,
    ]
    assert report["candidates"] == json.loads(native.stdout)["candidates"]

    rejected = tmp_path / "rejected"
    for options, message in (
        (["missing-service"], "missing from"),
        ([UI.name, UI.model_dump_json()], "more than once"),
        (["{not-json}"], "valid JSON"),
    ):
        flags = [part for value in options for part in ("--prioritize-service", value)]
        invalid = runner.invoke(
            app,
            [*command, *flags, "--evidence-dir", str(rejected)],
            standalone_mode=False,
        )
        assert isinstance(invalid.exception, BadParameter)
        assert message in invalid.exception.message
        assert invalid.exception.param_hint == "--prioritize-service"
        assert not rejected.exists()


def test_agent_cli_resolves_qualified_service_identities(tmp_path: Path) -> None:
    first = ServiceId(name="checkout", namespace="shop", environment="test")
    second = first.model_copy(update={"environment": "prod"})
    bundle = write_incident_bundle(
        tmp_path / "multi-environment",
        services=(first, second),
        incident=Incident(
            incident_id="multi-environment",
            source="fixture",
            observation_start=START,
            observation_end=END,
            available_signals=(Signal.METRICS,),
        ),
        metrics=(),
    )
    runner = CliRunner()
    evidence = tmp_path / "scoped"
    command = [
        "agent",
        str(bundle),
        "--queries",
        "1",
        "--evidence-dir",
        str(evidence),
        "--prioritize-service",
    ]
    ambiguous = runner.invoke(app, [*command, first.name], standalone_mode=False)
    assert isinstance(ambiguous.exception, BadParameter)
    assert "ambiguous" in ambiguous.exception.message and not evidence.exists()

    scoped = runner.invoke(app, [*command, first.model_dump_json()])
    assert scoped.exit_code == 0, scoped.output
    report = json.loads(scoped.stdout)
    (call,) = report["calls"]
    assert ServiceId.model_validate(call["service"]) == first
    assert call["status"] == Availability.EMPTY
    assert report["abstained"]


def test_agent_cli_uses_explicit_incident_time_to_bound_evidence(
    tmp_path: Path,
) -> None:
    _bundle(tmp_path)
    evidence = tmp_path / "cli-evidence"
    pivot = START + timedelta(seconds=9)
    limit = START + timedelta(seconds=19)
    offset = timezone(timedelta(hours=7))
    command = [
        "agent",
        str(tmp_path / "ob-agent"),
        "--queries",
        "1",
        "--window-seconds",
        "10",
        "--incident-at",
    ]
    result = CliRunner().invoke(
        app,
        [
            *command,
            pivot.astimezone(offset).isoformat(),
            "--evidence-dir",
            str(evidence),
        ],
    )
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert TimeWindow.model_validate(report["reference"]) == TimeWindow(
        start=START, end=pivot
    )
    assert TimeWindow.model_validate(report["incident"]) == TimeWindow(
        start=pivot, end=limit
    )
    (call,) = report["calls"]
    assert report["candidates"][0]["service"]["name"] == ORDERS.name
    artifact = json.loads(
        (evidence / f"{call['evidence']['artifact_id']}.json").read_text()
    )
    window = TimeWindow(start=START, end=limit)
    assert TimeWindow.model_validate(artifact["query"]["window"]) == window
    assert TimeWindow.model_validate(call["window"]) == window

    rejected = tmp_path / "invalid-evidence"
    for invalid in (
        START.isoformat(),
        END.isoformat(),
        pivot.replace(tzinfo=None).isoformat(),
    ):
        failure = CliRunner().invoke(
            app, [*command, invalid, "--evidence-dir", str(rejected)]
        )
        assert failure.exit_code == 2, failure.output
        assert "timezone-aware timestamp" in failure.output
        assert not rejected.exists()


def test_offline_cli_can_use_a_reference_ending_before_the_incident(
    tmp_path: Path,
) -> None:
    _bundle(tmp_path)
    evidence = tmp_path / "reference-evidence"
    reference_end = START + timedelta(seconds=6)
    pivot = MIDDLE + timedelta(seconds=1)
    bundle = str(tmp_path / "ob-agent")
    anchors = [
        "--reference-end",
        reference_end.astimezone(timezone(timedelta(hours=7))).isoformat(),
        "--incident-at",
        pivot.isoformat(),
    ]
    runner = CliRunner()
    agent = runner.invoke(
        app,
        [
            "agent",
            bundle,
            *anchors,
            "--window-seconds",
            "4",
            "--queries",
            "1",
            "--evidence-dir",
            str(evidence),
        ],
    )
    assert agent.exit_code == 0, agent.output
    report = json.loads(agent.stdout)
    reference = TimeWindow(start=START + timedelta(seconds=2), end=reference_end)
    incident = TimeWindow(start=pivot, end=pivot + timedelta(seconds=4))
    assert TimeWindow.model_validate(report["reference"]) == reference
    assert TimeWindow.model_validate(report["incident"]) == incident
    (call,) = report["calls"]
    assert TimeWindow.model_validate(call["window"]) == TimeWindow(
        start=reference.start, end=incident.end
    )
    assert (evidence / f"{call['evidence']['artifact_id']}.json").is_file()
    assert report["candidates"][0]["service"]["name"] == ORDERS.name

    investigate = runner.invoke(app, ["investigate", bundle, *anchors])
    assert investigate.exit_code == 0, investigate.output
    report = json.loads(investigate.stdout)
    assert TimeWindow.model_validate(report["reference"]) == TimeWindow(
        start=START, end=reference_end
    )
    assert TimeWindow.model_validate(report["incident"]) == TimeWindow(
        start=pivot, end=END
    )
    assert report["candidates"][0]["service"]["name"] == ORDERS.name

    rejected = tmp_path / "invalid-reference-evidence"
    for invalid in (
        START.isoformat(),
        (pivot + timedelta(seconds=1)).isoformat(),
        reference_end.replace(tzinfo=None).isoformat(),
    ):
        failure = runner.invoke(
            app,
            [
                "agent",
                bundle,
                "--incident-at",
                pivot.isoformat(),
                "--reference-end",
                invalid,
                "--evidence-dir",
                str(rejected),
            ],
        )
        assert failure.exit_code == 2, failure.output
        assert "timezone-aware timestamp" in failure.output
        assert not rejected.exists()


def test_metric_attributes_keep_overlaid_series_distinct() -> None:
    def samples(window: TimeWindow, value: float) -> list[MetricPoint]:
        return [
            MetricPoint(
                service=ORDERS,
                source="fixture",
                name="duration",
                timestamp=window.start + timedelta(seconds=i),
                value=measurement,
                attributes={"method": method},
            )
            for i in range(4)
            for method, measurement in (("GET", value), ("POST", 1))
        ]

    before, after = samples(REFERENCE, 1), samples(INCIDENT, 9)
    collapsed = RobustDetector().score(before, after)
    preserved = RobustDetector(preserve_attributes=True).score(before, after)
    reversed_result = RobustDetector(preserve_attributes=True).score(
        list(reversed(before)), list(reversed(after))
    )
    assert collapsed is not None and collapsed.score == 0
    assert preserved is not None and preserved.score > 0
    assert reversed_result == preserved


def test_trace_challenger_uses_the_raw_runner_up_and_deduplicates_errors(
    tmp_path: Path,
) -> None:
    def bundle(
        duplicate_errors: bool, directory: Path, *, errors: bool
    ) -> ReplayReader:
        metrics = [
            MetricPoint(
                service=service,
                source="fixture",
                name="duration",
                timestamp=window.start + timedelta(seconds=i),
                value=(
                    value
                    if window == INCIDENT and service == ORDERS
                    else value * 2
                    if window == INCIDENT and method == "GET"
                    else 1
                ),
                attributes={"method": method},
            )
            for service in (ORDERS, UI)
            for window in (REFERENCE, INCIDENT)
            for i in range(5)
            for method, value in (("GET", 10), ("POST", 1.1))
        ]
        traces = [
            TraceSpan(
                service=UI,
                source="fixture",
                name="request",
                trace_id=f"{window.start.timestamp()}-{i}",
                span_id=f"{i}-{repeat}",
                start=window.start + timedelta(seconds=i),
                end=window.start + timedelta(seconds=i, milliseconds=50),
                attributes={"otel.status_code": "ERROR"}
                if errors and window == INCIDENT
                else {},
            )
            for window in (REFERENCE, INCIDENT)
            for i in range(4 if window == INCIDENT else 5)
            for repeat in range(3 if duplicate_errors and window == INCIDENT else 1)
        ]
        return ReplayReader.from_bundle(
            write_incident_bundle(
                directory,
                services=[ORDERS, UI],
                metrics=metrics,
                traces=traces,
                incident=Incident(
                    incident_id="trace-fixture",
                    source="fixture",
                    observation_start=START,
                    observation_end=END,
                    available_signals=(Signal.METRICS, Signal.TRACES),
                ),
            )
        )

    scores: dict[tuple[bool, ServiceId], float] = {}
    for duplicate, name in ((False, "single"), (True, "duplicates")):
        reader = bundle(duplicate, tmp_path / name, errors=True)
        for attributes in (False, True):
            store = EvidenceStore(tmp_path / f"{name}-{attributes}")
            tools = InvestigationTools(
                reader,
                reader.incident,
                [ORDERS, UI],
                store,
                max_queries=3,
                timeout_seconds=10,
            )
            report = Investigator(
                Policy.TRACE_CHALLENGER, preserve_metric_attributes=attributes
            ).run(tools, [ORDERS, UI], reference=REFERENCE, incident=INCIDENT)
            assert [(row.service, row.signal) for row in report.calls] == [
                (ORDERS, Signal.METRICS),
                (UI, Signal.METRICS),
                (UI, Signal.TRACES),
            ]
            candidate = next(row for row in report.candidates if row.service == UI)
            assert "traces" in {store.load(ref)["signal"] for ref in candidate.evidence}
            key = (attributes, candidate.service)
            if duplicate:
                assert scores[key] == candidate.score
            else:
                scores[key] = candidate.score

    healthy = bundle(False, tmp_path / "healthy", errors=False)
    tools = InvestigationTools(
        healthy,
        healthy.incident,
        [ORDERS, UI],
        EvidenceStore(tmp_path / "healthy-evidence"),
        max_queries=3,
        timeout_seconds=10,
    )
    report = Investigator(Policy.TRACE_CHALLENGER).run(
        tools, [ORDERS, UI], reference=REFERENCE, incident=INCIDENT
    )
    assert report.calls[-1].signal is Signal.TRACES and report.calls[-1].status == "ok"
    assert [candidate.service for candidate in report.candidates] == [ORDERS]


@pytest.mark.parametrize(
    ("metric_status", "two_unavailable", "targets_hidden"),
    [
        (Availability.UNAVAILABLE, False, True),
        (Availability.UNAVAILABLE, True, False),
        (Availability.EMPTY, False, False),
    ],
)
def test_trace_fallback_reserves_the_fifth_query_for_a_unique_denied_metrics_cell(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    metric_status: Availability,
    two_unavailable: bool,
    targets_hidden: bool,
) -> None:
    catalog = ServiceId(name="catalog")
    worker = ServiceId(name="worker")
    inventory = [catalog, ORDERS, UI, worker]
    metrics = [
        MetricPoint(
            service=service,
            source="fixture",
            name="cpu",
            timestamp=window.start + timedelta(seconds=i),
            value=changed if window == INCIDENT else 1,
        )
        for service, changed in ((ORDERS, 1.1), (UI, 1.05), (worker, 1))
        for window in (REFERENCE, INCIDENT)
        for i in range(5)
    ]
    traces = [
        TraceSpan(
            service=catalog,
            source="fixture",
            name="request",
            trace_id=f"{window.start.timestamp()}-{i}",
            span_id=str(i),
            start=window.start + timedelta(seconds=i),
            end=window.start + timedelta(seconds=i, milliseconds=20),
            attributes={"otel.status_code": "ERROR"} if window == INCIDENT else {},
        )
        for window in (REFERENCE, INCIDENT)
        for i in range(5)
    ]
    reader = ReplayReader.from_bundle(
        write_incident_bundle(
            tmp_path / "trace-fallback",
            services=inventory,
            metrics=metrics,
            traces=traces,
            incident=Incident(
                incident_id="trace-fallback",
                source="fixture",
                observation_start=START,
                observation_end=END,
                available_signals=(Signal.METRICS, Signal.TRACES),
            ),
        )
    )
    original = reader.query_metrics

    def query_metrics(query: MetricQuery) -> QueryResult[MetricPoint]:
        if query.service == catalog or (two_unavailable and query.service == worker):
            return QueryResult[MetricPoint](status=metric_status, source="fixture")
        return original(query)

    monkeypatch.setattr(reader, "query_metrics", query_metrics)
    reports = {}
    for policy in (Policy.TRACE_CHALLENGER, Policy.TRACE_FALLBACK):
        store = EvidenceStore(tmp_path / policy.value)
        tools = InvestigationTools(
            reader, reader.incident, inventory, store, max_queries=5, timeout_seconds=10
        )
        reports[policy] = Investigator(policy).run(
            tools, inventory, reference=REFERENCE, incident=INCIDENT
        )
    challenger = reports[Policy.TRACE_CHALLENGER]
    fallback = reports[Policy.TRACE_FALLBACK]
    assert len(fallback.calls) == 5
    assert [call.evidence for call in fallback.calls[:4]] == [
        call.evidence for call in challenger.calls[:4]
    ]
    assert fallback.calls[4].signal == Signal.TRACES
    assert challenger.calls[4].service == UI
    assert fallback.calls[4].service == (catalog if targets_hidden else UI)
    assert fallback.candidates[0].service == (catalog if targets_hidden else ORDERS)
