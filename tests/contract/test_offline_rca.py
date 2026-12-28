import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from typer.testing import CliRunner

from siops.cli import app
from siops.rca import (
    GraphRanker,
    IsolationForestDetector,
    RCAEngine,
    RobustDetector,
    TemporalRanker,
)
from siops.rca.rankers import Dependency, build_dependencies
from siops.telemetry import (
    Incident,
    MetricPoint,
    ServiceId,
    Signal,
    TimeWindow,
    TraceSpan,
)
from siops.telemetry.bundle import write_incident_bundle
from siops.telemetry.replay import ReplayReader

START = datetime(2027, 1, 4, 10, tzinfo=UTC)
MIDDLE = START + timedelta(seconds=40)
END = MIDDLE + timedelta(seconds=40)
FRONTEND = ServiceId(name="frontend")
ORDERS = ServiceId(name="orders")


def _metrics(
    service: ServiceId, start: datetime, *, change: float = 0
) -> list[MetricPoint]:
    return [
        MetricPoint(
            service=service,
            source="fixture",
            timestamp=start + timedelta(seconds=i),
            name="cpu",
            value=1 + i % 10 / 10 + change,
        )
        for i in range(40)
    ]


def _span(
    trace: str, span: str, service: ServiceId, parent: str | None = None
) -> TraceSpan:
    return TraceSpan(
        service=service,
        source="fixture",
        trace_id=trace,
        span_id=span,
        parent_span_id=parent,
        name="request",
        start=MIDDLE,
        end=MIDDLE,
    )


def test_detectors_require_observed_comparable_metrics_and_score_a_shift() -> None:
    before = _metrics(ORDERS, START)
    unchanged = _metrics(ORDERS, MIDDLE)
    changed = _metrics(ORDERS, MIDDLE, change=5)
    for detector in (RobustDetector(), IsolationForestDetector()):
        assert detector.score(before, []) is None
        stable, anomalous = (
            detector.score(before, unchanged),
            detector.score(before, changed),
        )
        assert stable is not None and anomalous is not None
        assert stable.score == 0 < anomalous.score
        assert anomalous.shifts[0].onset == MIDDLE
        assert detector.score(before, changed) == anomalous


def test_dependencies_join_within_a_trace_and_graph_prioritizes_downstream() -> None:
    root = _span("t1", "parent", FRONTEND)
    child = _span("t1", "child", ORDERS, "parent")
    orphan = _span("t2", "child", ORDERS, "parent")
    edges = build_dependencies([child, orphan, root, child])
    assert edges == (Dependency(FRONTEND, ORDERS, 1),)
    ranks = GraphRanker().score({FRONTEND: 1.0, ORDERS: 0.9}, edges)
    assert ranks[ORDERS] > ranks[FRONTEND]


def test_temporal_ranker_favors_earlier_sustained_evidence() -> None:
    ranks = TemporalRanker().score(
        {FRONTEND: 1.0, ORDERS: 0.9},
        (),
        onsets={FRONTEND: MIDDLE + timedelta(seconds=5), ORDERS: MIDDLE},
    )
    assert ranks[ORDERS] > ranks[FRONTEND]


def test_offline_investigation_through_bundle_and_cli(tmp_path: Path) -> None:
    bundle = write_incident_bundle(
        tmp_path / "incident",
        services=(FRONTEND, ORDERS),
        incident=Incident(
            incident_id="ob-fixture",
            source="fixture",
            observation_start=START,
            observation_end=END,
            available_signals=(Signal.METRICS, Signal.TRACES),
        ),
        metrics=_metrics(FRONTEND, START)
        + _metrics(FRONTEND, MIDDLE)
        + _metrics(ORDERS, START)
        + _metrics(ORDERS, MIDDLE, change=5),
        traces=[_span("t1", "p", FRONTEND), _span("t1", "c", ORDERS, "p")],
    )
    result = CliRunner().invoke(app, ["investigate", str(bundle), "--ranker", "graph"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["status"] == "ranked"
    assert payload["candidates"][0]["service"]["name"] == "orders"
    assert payload["dependencies"][0]["caller"]["name"] == "frontend"
    assert "ground_truth" not in result.output

    masked = ReplayReader.from_bundle(bundle).with_missing_telemetry(
        seed=4101, percent=100
    )
    insufficient = RCAEngine().investigate(
        masked,
        reference=TimeWindow(start=START, end=MIDDLE),
        incident=TimeWindow(start=MIDDLE, end=END),
    )
    assert insufficient.status == "insufficient_evidence"
    assert insufficient.candidates == () and set(insufficient.skipped_services) == {
        FRONTEND,
        ORDERS,
    }
