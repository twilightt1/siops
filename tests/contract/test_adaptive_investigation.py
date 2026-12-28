import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from typer.testing import CliRunner

from siops.agent.evidence import EvidenceStore
from siops.agent.investigation import Investigator, Policy, StopReason
from siops.agent.tools import InvestigationTools
from siops.cli import app
from siops.telemetry import (
    Incident,
    LogRecord,
    MetricPoint,
    ServiceId,
    Signal,
    TimeWindow,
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


def _bundle(tmp_path: Path) -> ReplayReader:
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
            body="error placing order",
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
    assert [call.service for call in result.calls[:4]] == services[:4]
    assert result.calls[4].service == ORDERS and result.calls[4].signal is Signal.LOGS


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
    assert all(
        (evidence / f"{call['evidence']['artifact_id']}.json").is_file()
        for call in report["calls"]
    )
