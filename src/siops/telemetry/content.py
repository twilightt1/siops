"""Field projection for incident archives prepared for sharing."""

from collections.abc import Mapping

from .models import Signal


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
