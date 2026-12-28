"""Typed data access contract for live and replay adapters."""

from enum import StrEnum
from typing import Annotated, Generic, Protocol, Self, TypeVar

from pydantic import Field, model_validator

from .models import (
    LogRecord,
    MetricPoint,
    NonEmptyText,
    ServiceId,
    TelemetryModel,
    TimeWindow,
    TraceSpan,
)


class Availability(StrEnum):
    OK = "ok"
    EMPTY = "empty"
    UNAVAILABLE = "unavailable"


Record = TypeVar("Record", MetricPoint, LogRecord, TraceSpan, ServiceId)
LogSubstring = Annotated[str, Field(min_length=1)]


class QueryResult(TelemetryModel, Generic[Record]):
    """A batch and its provenance, with explicit data availability.

    EMPTY means the source answered and found no matches. UNAVAILABLE means
    the source could not answer (for example, missing or masked telemetry).
    """

    status: Availability
    source: NonEmptyText
    records: tuple[Record, ...] = ()
    truncated: bool = False

    @model_validator(mode="after")
    def _check_status(self) -> Self:
        if self.status is Availability.OK:
            if not self.records:
                raise ValueError("ok results require at least one record")
        elif self.records or self.truncated:
            raise ValueError(
                "empty and unavailable results cannot contain records or be truncated"
            )
        return self


class _WindowQuery(TelemetryModel):
    window: TimeWindow
    service: ServiceId | None = None
    limit: Annotated[int, Field(strict=True, gt=0)] = 1_000


class MetricQuery(_WindowQuery):
    name: NonEmptyText | None = None


class LogQuery(_WindowQuery):
    contains: LogSubstring | None = None


class TraceQuery(_WindowQuery):
    trace_id: NonEmptyText | None = None


class TelemetryReader(Protocol):
    """Read normalized records from one telemetry source.

    Windowed queries use event time (span start for traces). An omitted service
    matches all services. A supplied ServiceId matches the full identity.
    Apply filters before the limit and mark a batch truncated if more records
    matched. Return unavailable when the requested telemetry cannot be read.
    """

    def query_metrics(self, request: MetricQuery) -> QueryResult[MetricPoint]:
        """Read metric samples, optionally matching an exact metric name."""
        ...

    def search_logs(self, request: LogQuery) -> QueryResult[LogRecord]:
        """Read log events, optionally matching a case-sensitive body substring."""
        ...

    def get_traces(self, request: TraceQuery) -> QueryResult[TraceSpan]:
        """Read matching spans, optionally scoped to one trace ID."""
        ...

    def get_services(self) -> QueryResult[ServiceId]:
        """Return the source's service inventory."""
        ...
