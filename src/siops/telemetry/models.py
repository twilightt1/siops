"""Normalized telemetry and incident metadata shared by readers."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    FiniteFloat,
    JsonValue,
    SerializerFunctionWrapHandler,
    StringConstraints,
    model_serializer,
    model_validator,
)

NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def _parse_timestamp(value: object) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return datetime.fromisoformat(value)
    raise ValueError("use a timezone-aware datetime or ISO 8601 timestamp")


def _normalize_utc(value: datetime) -> datetime:
    try:
        return value.astimezone(UTC)
    except OverflowError as error:
        raise ValueError("timestamp is outside the representable UTC range") from error


UtcTimestamp = Annotated[
    AwareDatetime, BeforeValidator(_parse_timestamp), AfterValidator(_normalize_utc)
]


class TelemetryModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class ServiceId(TelemetryModel):
    """Logical service identity, with namespace and environment when known."""

    name: NonEmptyText
    namespace: NonEmptyText | None = None
    environment: NonEmptyText | None = None


class Signal(StrEnum):
    METRICS = "metrics"
    LOGS = "logs"
    TRACES = "traces"


class TimeWindow(TelemetryModel):
    """A non-empty half-open UTC interval [start, end)."""

    start: UtcTimestamp
    end: UtcTimestamp

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        if self.start >= self.end:
            raise ValueError("window start must precede end")
        return self

    def contains(self, timestamp: datetime) -> bool:
        return self.start <= timestamp < self.end


class _ServiceTelemetry(TelemetryModel):
    service: ServiceId
    source: NonEmptyText
    attributes: dict[str, JsonValue] = Field(default_factory=dict)


class MetricPoint(_ServiceTelemetry):
    """One numeric metric sample in the source's reported unit."""

    timestamp: UtcTimestamp
    name: NonEmptyText
    value: Annotated[FiniteFloat, Field(strict=True)]
    unit: NonEmptyText | None = None


class LogRecord(_ServiceTelemetry):
    """One log event with optional severity and trace correlation."""

    timestamp: UtcTimestamp
    body: str
    severity_text: NonEmptyText | None = None
    trace_id: NonEmptyText | None = None
    span_id: NonEmptyText | None = None


class TraceSpan(_ServiceTelemetry):
    """One operation in a trace. Root spans can omit the parent ID."""

    trace_id: NonEmptyText
    span_id: NonEmptyText
    parent_span_id: NonEmptyText | None = None
    name: NonEmptyText
    start: UtcTimestamp
    end: UtcTimestamp

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        if self.start > self.end:
            raise ValueError("span end must not precede its start")
        return self


class Incident(TelemetryModel):
    """Agent-visible observation metadata. Evaluation labels live separately."""

    schema_version: Literal["0.1"] = "0.1"
    incident_id: NonEmptyText
    observation_start: UtcTimestamp
    observation_end: UtcTimestamp
    available_signals: tuple[Signal, ...]
    source: NonEmptyText
    content_profile: Literal["strip-content"] | None = None

    @model_serializer(mode="wrap")
    def _serialize_incident(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, object]:
        result: dict[str, object] = handler(self)
        if self.content_profile is None:
            result.pop("content_profile", None)
        return result

    @model_validator(mode="after")
    def _check_observation(self) -> Self:
        if self.observation_start >= self.observation_end:
            raise ValueError("observation start must precede end")
        if len(set(self.available_signals)) != len(self.available_signals):
            raise ValueError("available signals must be unique")
        return self
