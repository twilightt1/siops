"""Field projection for incident archives prepared for sharing."""

from collections.abc import Mapping
from typing import TypeVar

from .models import LogRecord, MetricPoint, Signal, TraceSpan

_Record = TypeVar("_Record", MetricPoint, LogRecord, TraceSpan)


def stripped_fields(signal: Signal) -> dict[str, str | None]:
    if signal is Signal.LOGS:
        return {"body": "", "severity_text": None}
    if signal is Signal.TRACES:
        return {"name": "operation"}
    return {}


def stripped_attributes(
    signal: Signal, attributes: Mapping[str, object]
) -> dict[str, str]:
    status = attributes.get("otel.status_code")
    if (
        signal is Signal.TRACES
        and isinstance(status, str)
        and status in ("OK", "ERROR")
    ):
        return {"otel.status_code": status}
    return {}


def strip_record_content(record: _Record, signal: Signal) -> _Record:
    """Create a record projection without message bodies or free-form attributes."""
    return record.model_copy(
        update=stripped_fields(signal)
        | {"attributes": stripped_attributes(signal, record.attributes)}
    )
