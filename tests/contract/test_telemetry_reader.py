from datetime import UTC, datetime, timedelta
from typing import TypeVar

import pytest

from siops.telemetry import (
    Availability,
    LogQuery,
    LogRecord,
    MetricPoint,
    MetricQuery,
    QueryResult,
    ServiceId,
    TelemetryReader,
    TimeWindow,
    TraceQuery,
    TraceSpan,
)

START = datetime(2027, 1, 4, 10, tzinfo=UTC)
END = START + timedelta(minutes=10)
WINDOW = TimeWindow(start=START, end=END)
SERVICE = ServiceId(name="catalogue", namespace="shop", environment="dev")
OTHER = ServiceId(name="catalogue", namespace="shop", environment="staging")
SOURCE = "fixture"

Event = TypeVar("Event", MetricPoint, LogRecord, TraceSpan)


def _batch(
    result_type: type[QueryResult[Event]], rows: list[Event], limit: int
) -> QueryResult[Event]:
    return result_type(
        status=Availability.OK if rows else Availability.EMPTY,
        source=SOURCE,
        records=tuple(rows[:limit]),
        truncated=len(rows) > limit,
    )


class SyntheticReader:
    """A test double for verifying the boundary without a backend."""

    def __init__(self, *, metrics_available: bool = True) -> None:
        self.metrics_available = metrics_available

    def query_metrics(self, request: MetricQuery) -> QueryResult[MetricPoint]:
        if not self.metrics_available:
            return QueryResult[MetricPoint](
                status=Availability.UNAVAILABLE, source=SOURCE
            )
        points = [
            MetricPoint(
                service=service, source=SOURCE, timestamp=time, name=name, value=value
            )
            for service, time, name, value in (
                (OTHER, START, "cpu", 5),
                (SERVICE, START, "memory", 32),
                (SERVICE, START, "cpu", 0),
                (SERVICE, START + timedelta(seconds=1), "cpu", 7),
                (SERVICE, END, "cpu", 8),
            )
        ]
        matches = [
            point
            for point in points
            if request.window.contains(point.timestamp)
            and (request.service is None or request.service == point.service)
            and (request.name is None or request.name == point.name)
        ]
        return _batch(QueryResult[MetricPoint], matches, request.limit)

    def search_logs(self, request: LogQuery) -> QueryResult[LogRecord]:
        events = [
            LogRecord(service=service, source=SOURCE, timestamp=time, body=body)
            for service, time, body in (
                (OTHER, START, "cache hit"),
                (SERVICE, START, "cache miss"),
                (SERVICE, START, "cache hit"),
                (SERVICE, END, "cache miss after cutoff"),
            )
        ]
        matches = [
            event
            for event in events
            if request.window.contains(event.timestamp)
            and (request.service is None or request.service == event.service)
            and (request.contains is None or request.contains in event.body)
        ]
        return _batch(QueryResult[LogRecord], matches, request.limit)

    def get_traces(self, request: TraceQuery) -> QueryResult[TraceSpan]:
        spans = [
            TraceSpan(
                service=service,
                source=SOURCE,
                trace_id=trace_id,
                span_id=span_id,
                name="request",
                start=time,
                end=time + timedelta(seconds=2),
            )
            for service, time, trace_id, span_id in (
                (SERVICE, START - timedelta(seconds=1), "trace-a", "early"),
                (SERVICE, START, "trace-a", "matching"),
                (OTHER, START, "trace-a", "staging"),
                (SERVICE, START, "trace-b", "other-trace"),
                (SERVICE, END, "trace-a", "late"),
            )
        ]
        matches = [
            span
            for span in spans
            if request.window.contains(span.start)
            and (request.service is None or request.service == span.service)
            and (request.trace_id is None or request.trace_id == span.trace_id)
        ]
        return _batch(QueryResult[TraceSpan], matches, request.limit)

    def get_services(self) -> QueryResult[ServiceId]:
        return QueryResult[ServiceId](
            status=Availability.OK, source=SOURCE, records=(SERVICE, OTHER)
        )


@pytest.fixture
def reader() -> TelemetryReader:
    return SyntheticReader()


def test_metric_zero_is_preserved_and_filters_precede_the_limit(
    reader: TelemetryReader,
) -> None:
    result = reader.query_metrics(
        MetricQuery(window=WINDOW, service=SERVICE, name="cpu", limit=1)
    )

    assert result.status is Availability.OK
    assert result.source == SOURCE
    assert len(result.records) == 1
    assert result.records[0].value == 0
    assert result.records[0].timestamp == START
    assert result.truncated
    assert (
        QueryResult[MetricPoint].model_validate_json(result.model_dump_json()) == result
    )

    full = reader.query_metrics(MetricQuery(window=WINDOW, service=SERVICE, name="cpu"))
    assert [point.value for point in full.records] == [0, 7]
    assert not full.truncated


def test_unavailable_telemetry_differs_from_empty(reader: TelemetryReader) -> None:
    request = MetricQuery(window=WINDOW, name="unknown")
    available = reader.query_metrics(request)
    unavailable_reader: TelemetryReader = SyntheticReader(metrics_available=False)
    unavailable = unavailable_reader.query_metrics(request)

    assert available.status is Availability.EMPTY
    assert unavailable.status is Availability.UNAVAILABLE
    assert available.records == unavailable.records == ()


def test_reader_returns_typed_logs_spans_and_service_inventory(
    reader: TelemetryReader,
) -> None:
    logs = reader.search_logs(LogQuery(window=WINDOW, service=SERVICE, contains="miss"))
    spans = reader.get_traces(
        TraceQuery(window=WINDOW, service=SERVICE, trace_id="trace-a")
    )
    services = reader.get_services()

    assert logs.status is spans.status is services.status is Availability.OK
    assert [event.body for event in logs.records] == ["cache miss"]
    assert [span.span_id for span in spans.records] == ["matching"]
    assert services.records == (SERVICE, OTHER)
