"""Resolve the reference and incident windows for local RCA commands."""

from datetime import datetime, timedelta

import typer
from pydantic import TypeAdapter

from siops.telemetry import Incident, TimeWindow
from siops.telemetry.models import UtcTimestamp

_TIMESTAMP = TypeAdapter[datetime](UtcTimestamp)


def incident_windows(
    metadata: Incident, incident_at: str | None, window_seconds: int | None = None
) -> tuple[TimeWindow, TimeWindow]:
    start, end = metadata.observation_start, metadata.observation_end
    try:
        pivot = (
            start + (end - start) / 2
            if incident_at is None
            else _TIMESTAMP.validate_python(incident_at)
        )
        if not start < pivot < end:
            raise ValueError("invalid observation split")
    except ValueError as error:
        raise typer.BadParameter(
            "Use a timezone-aware timestamp inside the bundle window.",
            param_hint="--incident-at",
        ) from error
    if window_seconds is not None:
        try:
            width = timedelta(seconds=window_seconds)
        except OverflowError as error:
            raise typer.BadParameter(
                "Window duration is too large.", param_hint="--window-seconds"
            ) from error
        start = pivot - min(pivot - start, width)
        end = pivot + min(end - pivot, width)
    return TimeWindow(start=start, end=pivot), TimeWindow(start=pivot, end=end)
