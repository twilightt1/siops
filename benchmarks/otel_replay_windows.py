"""The alert and observation windows needed to replay a captured incident."""

import re
from pathlib import Path
from typing import Literal, Self

from pydantic import model_validator

from siops.alerts import Alert
from siops.telemetry import TimeWindow
from siops.telemetry.models import TelemetryModel
from siops.triage import TriageRun


class ReplayWindow(TelemetryModel):
    incident_id: str
    alert: Alert
    window: TimeWindow
    status: Literal[
        "investigated",
        "insufficient_history",
        "waiting_for_window",
        "missing_telemetry",
    ]

    @model_validator(mode="after")
    def validate_window(self) -> Self:
        if not re.fullmatch(r"alert-[0-9]{4,}", self.incident_id):
            raise ValueError("expected a generated alert ID")
        if not self.window.contains(self.alert.detected_at):
            raise ValueError("alert must be inside the observation window")
        return self


class ReplayWindows(TelemetryModel):
    schema_version: Literal["0.1"] = "0.1"
    failures: int
    window_seconds: float
    entries: tuple[ReplayWindow, ...]

    @classmethod
    def from_triage(cls, source: Path) -> Self:
        triage = TriageRun.model_validate_json(source.read_bytes())
        return cls(
            failures=triage.failures,
            window_seconds=triage.window_seconds,
            entries=tuple(
                ReplayWindow(
                    incident_id=entry.incident_id,
                    alert=entry.alert,
                    window=entry.window,
                    status=entry.status,
                )
                for entry in triage.entries
            ),
        )

    @classmethod
    def read(cls, directory: Path) -> Self:
        snapshot = directory / "windows.json"
        if snapshot.exists():
            return cls.model_validate_json(snapshot.read_bytes())
        return cls.from_triage(directory / "triage.json")
