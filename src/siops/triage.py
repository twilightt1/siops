"""Turn observed probe alerts into local, auditable RCA runs."""

from collections.abc import Iterable
from datetime import datetime, timedelta
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, Self

from pydantic import model_validator

from siops.adapters.otlp import OTLPFileReader
from siops.agent.evidence import EvidenceStore
from siops.agent.investigation import InvestigationReport, Investigator, Policy
from siops.agent.tools import InvestigationTools
from siops.alerts import Alert, ProbeOutcome, detect_alerts
from siops.telemetry import ServiceId, TimeWindow
from siops.telemetry.models import TelemetryModel


class TriageEntry(TelemetryModel):
    incident_id: str
    alert: Alert
    window: TimeWindow
    status: Literal[
        "investigated",
        "insufficient_history",
        "waiting_for_window",
        "missing_telemetry",
    ]
    investigation: InvestigationReport | None = None

    @model_validator(mode="after")
    def _check_investigation(self) -> Self:
        if (self.status == "investigated") != (self.investigation is not None):
            raise ValueError("investigated entries must carry an investigation")
        if not self.window.contains(self.alert.detected_at):
            raise ValueError("alert must be inside its observation window")
        return self


class TriageRun(TelemetryModel):
    schema_version: Literal["0.1"] = "0.1"
    failures: int
    recoveries: int
    max_gap_seconds: float
    window_seconds: float
    max_queries: int
    timeout_seconds: float
    entries: tuple[TriageEntry, ...]


def _track_outcomes(
    outcomes: Iterable[ProbeOutcome],
    bounds: dict[ServiceId, tuple[datetime, datetime]],
) -> Iterable[ProbeOutcome]:
    for outcome in outcomes:
        stamp = outcome.observed_at
        first, _ = bounds.get(outcome.service, (stamp, stamp))
        bounds[outcome.service] = (first, stamp)
        yield outcome


def triage_probes(
    outcomes: Iterable[ProbeOutcome],
    telemetry: Path,
    destination: Path,
    *,
    failures: int = 2,
    recoveries: int = 2,
    max_gap: timedelta = timedelta(seconds=10),
    window: timedelta = timedelta(seconds=30),
    max_queries: int = 5,
    timeout: float = 30,
) -> TriageRun:
    """Read probe completion times, then analyze bounded Collector snapshots.

    Invoke after the Collector has flushed its batches. A probe monitor must
    cover both sides of the alert for its incident window to be investigated.
    """
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    if (
        window <= timedelta(0)
        or max_queries < 1
        or not isfinite(timeout)
        or timeout <= 0
    ):
        raise ValueError("window, timeout and query budget must be positive")
    bounds: dict[ServiceId, tuple[datetime, datetime]] = {}
    alerts = detect_alerts(
        _track_outcomes(outcomes, bounds),
        failures=failures,
        recoveries=recoveries,
        max_gap=max_gap,
    )
    entries = []
    with TemporaryDirectory(prefix=".triage-", dir=destination.parent) as temporary:
        staging = Path(temporary) / "output"
        staging.mkdir()
        for number, alert in enumerate(alerts, 1):
            incident_id = f"alert-{number:04d}"
            pivot = alert.detected_at
            start, end = pivot - window, pivot + window
            window_spec = TimeWindow(start=start, end=end)
            first, last = bounds[alert.service]
            entry = TriageEntry(
                incident_id=incident_id,
                alert=alert,
                window=window_spec,
                status="waiting_for_window",
            )
            if first > start:
                entries.append(
                    entry.model_copy(update={"status": "insufficient_history"})
                )
                continue
            if last < end:
                entries.append(entry)
                continue
            reader = OTLPFileReader(
                telemetry,
                incident_id=incident_id,
                window=window_spec,
                completed_spans_only=True,
            )
            services = reader.get_services().records
            if not services:
                entries.append(entry.model_copy(update={"status": "missing_telemetry"}))
                continue
            case = staging / incident_id
            case.mkdir()
            reader.export_bundle(case / "bundle")
            tools = InvestigationTools(
                reader,
                reader.incident,
                services,
                EvidenceStore(case / "evidence"),
                max_queries=max_queries,
                timeout_seconds=timeout,
                as_of=end,
            )
            result = Investigator(Policy.FIXED).run(
                tools,
                services,
                reference=TimeWindow(start=start, end=pivot),
                incident=TimeWindow(start=pivot, end=end),
            )
            entries.append(
                entry.model_copy(
                    update={"status": "investigated", "investigation": result}
                )
            )
        output = TriageRun(
            failures=failures,
            recoveries=recoveries,
            max_gap_seconds=max_gap.total_seconds(),
            window_seconds=window.total_seconds(),
            max_queries=max_queries,
            timeout_seconds=timeout,
            entries=tuple(entries),
        )
        (staging / "triage.json").write_text(
            output.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
        staging.rename(destination)
    return output
