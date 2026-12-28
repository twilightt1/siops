from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event

import pytest

from siops.agent.evidence import EvidenceRef, EvidenceStore
from siops.agent.tools import (
    InvestigationTools,
    ToolBudgetExhausted,
    ToolExecutionError,
)
from siops.telemetry import (
    Availability,
    Incident,
    LogQuery,
    MetricPoint,
    MetricQuery,
    QueryResult,
    ServiceId,
    Signal,
    TimeWindow,
)
from siops.telemetry.bundle import write_incident_bundle
from siops.telemetry.replay import ReplayReader

START = datetime(2027, 1, 4, 10, tzinfo=UTC)
END = START + timedelta(seconds=10)
WINDOW = TimeWindow(start=START, end=END)
SERVICE = ServiceId(name="catalogue")
POINT = MetricPoint(
    service=SERVICE, name="cpu", value=2, source="fixture", timestamp=START
)
REQUEST = MetricQuery(window=WINDOW, service=SERVICE, limit=2)


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    return write_incident_bundle(
        tmp_path / "ob-tools",
        services=[SERVICE],
        metrics=[POINT],
        incident=Incident(
            incident_id="ob-tools",
            observation_start=START,
            observation_end=END,
            source="fixture",
            available_signals=(Signal.METRICS,),
        ),
    )


def test_tool_budget_counts_unavailable_queries_and_stores_exact_results(
    bundle: Path, tmp_path: Path
) -> None:
    reader = ReplayReader.from_bundle(bundle)
    store = EvidenceStore(tmp_path / "evidence")
    tools = InvestigationTools(
        reader, reader.incident, [SERVICE], store, max_queries=2, timeout_seconds=10
    )
    observed = tools.query_metrics(REQUEST)
    artifact = store.load(observed.evidence)
    assert artifact["query"] == REQUEST.model_dump(mode="json")
    assert artifact["response"] == observed.result.model_dump(mode="json")
    assert artifact["incident_id"] == "ob-tools"
    assert observed.result.records == (POINT,)
    unavailable = tools.search_logs(LogQuery(window=WINDOW, service=SERVICE))
    assert unavailable.result.status is Availability.UNAVAILABLE
    assert [call.evidence for call in tools.calls] == [
        observed.evidence,
        unavailable.evidence,
    ]
    with pytest.raises(ToolBudgetExhausted):
        tools.query_metrics(REQUEST)


def test_cutoff_is_enforced_and_late_evidence_is_withheld(
    bundle: Path, tmp_path: Path
) -> None:
    class SlowReader(ReplayReader):
        def query_metrics(self, request: MetricQuery) -> QueryResult[MetricPoint]:
            time[0] = 2
            return super().query_metrics(request)

    time = [0.0]
    reader = SlowReader(bundle, ReplayReader.from_bundle(bundle).incident)
    cutoff = START + timedelta(seconds=1)
    tools = InvestigationTools(
        reader,
        reader.incident,
        [SERVICE],
        EvidenceStore(tmp_path / "evidence"),
        max_queries=2,
        timeout_seconds=1,
        as_of=cutoff,
        clock=lambda: time[0],
    )
    with pytest.raises(ValueError, match="beyond"):
        tools.query_metrics(REQUEST)
    assert tools.remaining_queries == 2
    with pytest.raises(ToolBudgetExhausted, match="completed after"):
        tools.query_metrics(
            MetricQuery(window=TimeWindow(start=START, end=cutoff), service=SERVICE)
        )
    assert tools.calls[0].late and tools.calls[0].evidence is not None
    assert tools.remaining_queries == 1


def test_budget_reserves_inflight_calls_and_rejects_unscoped_backend_results(
    bundle: Path, tmp_path: Path
) -> None:
    entered, release = Event(), Event()

    class InvalidReader(ReplayReader):
        def query_metrics(self, request: MetricQuery) -> QueryResult[MetricPoint]:
            entered.set()
            assert release.wait(5)
            other = MetricPoint(
                service=ServiceId(name="other"),
                name="cpu",
                value=9,
                source="fixture",
                timestamp=START,
            )
            return QueryResult[MetricPoint](
                status=Availability.OK, source="fixture", records=(other,)
            )

    reader = InvalidReader(bundle, ReplayReader.from_bundle(bundle).incident)
    destination = tmp_path / "evidence"
    tools = InvestigationTools(
        reader,
        reader.incident,
        [SERVICE],
        EvidenceStore(destination),
        max_queries=1,
        timeout_seconds=5,
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        active = pool.submit(tools.query_metrics, REQUEST)
        try:
            assert entered.wait(5)
            with pytest.raises(ToolBudgetExhausted):
                tools.query_metrics(REQUEST)
        finally:
            release.set()
        with pytest.raises(ToolExecutionError):
            active.result(timeout=5)
    assert len(tools.calls) == 1 and tools.calls[0].status == "error"
    assert not list(destination.iterdir())


def test_evidence_artifacts_are_content_addressed_and_detect_tampering(
    tmp_path: Path,
) -> None:
    store = EvidenceStore(tmp_path)
    result = QueryResult[MetricPoint](
        status=Availability.OK, source="fixture", records=(POINT,)
    )
    ref = store.save(
        incident_id="ob-tools", signal=Signal.METRICS, request=REQUEST, result=result
    )
    assert ref == store.save(
        incident_id="ob-tools", signal=Signal.METRICS, request=REQUEST, result=result
    )
    with pytest.raises(ValueError, match="invalid evidence"):
        store.load(EvidenceRef("../labels"))
    (tmp_path / f"{ref.artifact_id}.json").write_text("{}")
    with pytest.raises(ValueError, match="checksum"):
        store.load(ref)
