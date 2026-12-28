"""Public schemas and reader interface for normalized telemetry."""

from .models import (
    Incident,
    LogRecord,
    MetricPoint,
    ServiceId,
    Signal,
    TimeWindow,
    TraceSpan,
)
from .reader import (
    Availability,
    LogQuery,
    MetricQuery,
    QueryResult,
    TelemetryReader,
    TraceQuery,
)

__all__ = [
    "Availability",
    "Incident",
    "LogQuery",
    "LogRecord",
    "MetricPoint",
    "MetricQuery",
    "QueryResult",
    "ServiceId",
    "Signal",
    "TelemetryReader",
    "TimeWindow",
    "TraceQuery",
    "TraceSpan",
]
