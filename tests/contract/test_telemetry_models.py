from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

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

START = datetime(2027, 1, 4, 10, tzinfo=UTC)
END = START + timedelta(minutes=10)
SERVICE = ServiceId(name="catalogue", namespace="shop", environment="dev")
METRIC = MetricPoint(
    service=SERVICE, source="fixture", timestamp=START, name="cpu", value=0
)


def test_window_normalizes_offsets_and_is_half_open() -> None:
    window = TimeWindow.model_validate(
        {"start": "2027-01-04T17:00:00+07:00", "end": "2027-01-04T10:10:00Z"}
    )

    assert window.start == START
    assert window.start.tzinfo is UTC
    assert window.contains(START)
    assert not window.contains(START - timedelta(microseconds=1))
    assert not window.contains(END)


@pytest.mark.parametrize(
    "start", ["2027-01-04T10:00:00", datetime(2027, 1, 4), 1_800_000_000]
)
def test_window_requires_explicit_time_zone(start: object) -> None:
    with pytest.raises(ValidationError):
        TimeWindow.model_validate({"start": start, "end": END})


def test_timestamp_must_be_representable_after_utc_conversion() -> None:
    with pytest.raises(ValidationError, match="representable UTC range"):
        TimeWindow.model_validate({"start": "0001-01-01T00:00:00+07:00", "end": END})


@pytest.mark.parametrize("end", [START, START - timedelta(seconds=1)])
def test_window_requires_forward_time(end: datetime) -> None:
    with pytest.raises(ValidationError):
        TimeWindow(start=START, end=end)


def test_normalized_records_round_trip_with_provenance_and_correlation() -> None:
    root = TraceSpan(
        service=SERVICE,
        source="fixture",
        trace_id="trace-1",
        span_id="root",
        name="GET /products",
        start=START,
        end=END,
        attributes={"http.status_code": 200, "tags": ["synthetic", True]},
    )
    child = TraceSpan(
        service=SERVICE,
        source="fixture",
        trace_id=root.trace_id,
        span_id="child",
        parent_span_id=root.span_id,
        name="cache.lookup",
        start=START,
        end=START,
    )
    log = LogRecord(
        service=SERVICE,
        source="fixture",
        timestamp=START,
        body="cache miss",
        severity_text="INFO",
        trace_id=child.trace_id,
        span_id=child.span_id,
    )
    metric = MetricPoint(
        service=SERVICE,
        source="fixture",
        timestamp=START,
        name="cpu",
        value=0,
        unit="%",
    )

    for record in (root, child, log, metric):
        assert type(record).model_validate_json(record.model_dump_json()) == record


@pytest.mark.parametrize(
    "value", [float("nan"), float("inf"), float("-inf"), True, "0"]
)
def test_metric_requires_a_finite_numeric_value(value: object) -> None:
    with pytest.raises(ValidationError):
        MetricPoint.model_validate({**METRIC.model_dump(), "value": value})


def test_span_cannot_end_before_it_starts() -> None:
    with pytest.raises(ValidationError):
        TraceSpan(
            service=SERVICE,
            source="fixture",
            trace_id="trace-1",
            span_id="span-1",
            name="operation",
            start=END,
            end=START,
        )


def test_incident_serialization_contains_only_observation_metadata() -> None:
    incident = Incident(
        incident_id="incident-001",
        observation_start=START,
        observation_end=END,
        available_signals=(Signal.METRICS, Signal.TRACES),
        source="fixture",
    )

    assert incident.model_dump(mode="json") == {
        "schema_version": "0.1",
        "incident_id": "incident-001",
        "observation_start": "2027-01-04T10:00:00Z",
        "observation_end": "2027-01-04T10:10:00Z",
        "available_signals": ["metrics", "traces"],
        "source": "fixture",
    }
    assert Incident.model_validate_json(incident.model_dump_json()) == incident


@pytest.mark.parametrize(
    "extra",
    [
        {"ground_truth": {"service": "catalogue"}},
        {"fault_type": "loss"},
        {"root_cause": "catalogue"},
    ],
)
def test_incident_rejects_evaluation_fields(extra: dict[str, object]) -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        Incident.model_validate(
            {
                "incident_id": "incident-001",
                "observation_start": START,
                "observation_end": END,
                "available_signals": [],
                "source": "fixture",
                **extra,
            }
        )


@pytest.mark.parametrize("limit", [0, -1, True, "20"])
def test_query_requires_a_positive_integer_limit(limit: object) -> None:
    with pytest.raises(ValidationError):
        MetricQuery.model_validate(
            {"window": {"start": START, "end": END}, "limit": limit}
        )


@pytest.mark.parametrize(
    ("status", "records", "truncated"),
    [
        (Availability.OK, (), False),
        (Availability.EMPTY, (METRIC,), False),
        (Availability.UNAVAILABLE, (METRIC,), False),
        (Availability.EMPTY, (), True),
        (Availability.UNAVAILABLE, (), True),
    ],
)
def test_query_result_rejects_inconsistent_state(
    status: Availability, records: tuple[MetricPoint, ...], truncated: bool
) -> None:
    with pytest.raises(ValidationError):
        QueryResult[MetricPoint](
            status=status, source="fixture", records=records, truncated=truncated
        )


def test_query_result_rejects_records_from_another_modality() -> None:
    with pytest.raises(ValidationError):
        QueryResult[LogRecord].model_validate(
            {"status": "ok", "source": "fixture", "records": [METRIC.model_dump()]}
        )
