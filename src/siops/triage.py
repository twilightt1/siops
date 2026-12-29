"""Turn observed probe alerts into local, auditable RCA runs."""

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from siops.adapters.otlp import OTLPFileReader
from siops.agent.evidence import EvidenceStore
from siops.agent.investigation import (
    DEFAULT_LOG_CONTAINS,
    InvestigationReport,
    Investigator,
    Policy,
)
from siops.agent.priorities import ServiceSelection, resolve_priorities
from siops.agent.tools import InvestigationTools
from siops.alerts import Alert, AlertDetector, ProbeOutcome
from siops.telemetry import Incident, ServiceId, TelemetryReader, TimeWindow
from siops.telemetry.models import TelemetryModel


class ReplaySettings(TelemetryModel):
    """Recorded investigation settings not included in the query report."""

    priorities: tuple[ServiceId, ...]
    preserve_metric_attributes: bool
    record_limit: Annotated[int, Field(strict=True, ge=1)]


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
    replay_settings: ReplaySettings | None = None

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


class TriageSession:
    """An incremental alert ledger shared by file replay and the watcher."""

    def __init__(
        self,
        telemetry: Path,
        *,
        failures: int = 2,
        recoveries: int = 2,
        max_gap: timedelta = timedelta(seconds=10),
        window: timedelta = timedelta(seconds=30),
        max_queries: int = 5,
        timeout: float = 30,
        investigator: Investigator | None = None,
        bundle_input: bool = False,
        strip_content: bool = False,
        prioritize_services: Sequence[ServiceSelection] = (),
    ) -> None:
        if (
            window <= timedelta(0)
            or max_queries < 1
            or not isfinite(timeout)
            or timeout <= 0
        ):
            raise ValueError("window, timeout and query budget must be positive")
        self._detector = AlertDetector(failures, recoveries, max_gap)
        self._options = TriageRun(
            failures=failures,
            recoveries=recoveries,
            max_gap_seconds=max_gap.total_seconds(),
            window_seconds=window.total_seconds(),
            max_queries=max_queries,
            timeout_seconds=timeout,
            entries=(),
        )
        self._window = window
        self._telemetry = telemetry
        self._bundle_input = bundle_input
        self._strip_content = strip_content
        self._prioritize_services = tuple(prioritize_services)
        self._investigator = (
            investigator
            if investigator is not None
            else Investigator(
                Policy.FIXED,
                log_contains=None if strip_content else DEFAULT_LOG_CONTAINS,
            )
        )
        if strip_content and self._investigator.log_contains is not None:
            raise ValueError("content-stripped capture requires unfiltered log queries")
        self._bounds: dict[ServiceId, tuple[datetime, datetime]] = {}
        self._entries: list[TriageEntry] = []
        self._waiting: set[int] = set()

    def observe(
        self, outcome: ProbeOutcome
    ) -> tuple[Literal["opened", "recovered"], TriageEntry] | None:
        change = self._detector.observe(outcome)
        stamp = outcome.observed_at
        first, _ = self._bounds.get(outcome.service, (stamp, stamp))
        self._bounds[outcome.service] = (first, stamp)
        if change is None:
            return None
        index, alert = change
        if alert.recovered_at is not None:
            updated = self._entries[index].model_copy(update={"alert": alert})
            self._entries[index] = updated
            return "recovered", updated
        start, end = alert.detected_at - self._window, alert.detected_at + self._window
        entry = TriageEntry(
            incident_id=f"alert-{index + 1:04d}",
            alert=alert,
            window=TimeWindow(start=start, end=end),
            status="insufficient_history" if first > start else "waiting_for_window",
        )
        self._entries.append(entry)
        if entry.status == "waiting_for_window":
            self._waiting.add(index)
        return "opened", entry

    def investigate_ready(
        self, destination: Path, *, settled_through: datetime | None = None
    ) -> Iterable[TriageEntry]:
        """Publish incidents whose monitor and optional settling horizon cover the window."""
        for index in sorted(self._waiting):
            entry = self._entries[index]
            _, last = self._bounds[entry.alert.service]
            if last < entry.window.end or (
                settled_through is not None and settled_through < entry.window.end
            ):
                continue
            closed = self._investigate(entry, destination)
            self._entries[index] = closed
            self._waiting.remove(index)
            yield closed

    def _investigate(self, entry: TriageEntry, destination: Path) -> TriageEntry:
        pivot = entry.alert.detected_at
        with TemporaryDirectory(prefix=".incident-", dir=destination) as temporary:
            case = Path(temporary) / "incident"
            case.mkdir()
            reader, incident = self._capture(entry, case / "bundle")
            services = reader.get_services().records
            if not services:
                return entry.model_copy(update={"status": "missing_telemetry"})
            tools = InvestigationTools(
                reader,
                incident,
                services,
                EvidenceStore(case / "evidence"),
                max_queries=self._options.max_queries,
                timeout_seconds=self._options.timeout_seconds,
                as_of=entry.window.end,
            )
            priorities = resolve_priorities(
                self._prioritize_services, services, strict=False
            )
            result = self._investigator.run(
                tools,
                services,
                reference=TimeWindow(start=entry.window.start, end=pivot),
                incident=TimeWindow(start=pivot, end=entry.window.end),
                priorities=priorities,
            )
            case.rename(destination / entry.incident_id)
        settings = None
        if (
            type(self._investigator) is Investigator
            and self._investigator.scheduler is None
        ):
            settings = ReplaySettings(
                priorities=tuple(priorities),
                preserve_metric_attributes=self._investigator.preserve_metric_attributes,
                record_limit=self._investigator.record_limit,
            )
        return entry.model_copy(
            update={
                "status": "investigated",
                "investigation": result,
                "replay_settings": settings,
            }
        )

    def _capture(
        self, entry: TriageEntry, destination: Path
    ) -> tuple[TelemetryReader, Incident]:
        if self._bundle_input:
            from siops.telemetry.bundle import export_bundle_window
            from siops.telemetry.replay import ReplayReader

            export_bundle_window(
                self._telemetry,
                destination,
                incident_id=entry.incident_id,
                window=entry.window,
                strip_content=self._strip_content,
            )
            reader = ReplayReader.from_bundle(destination)
            return reader, reader.incident
        live = OTLPFileReader(
            self._telemetry,
            incident_id=entry.incident_id,
            window=entry.window,
            completed_spans_only=True,
            strip_content=self._strip_content,
        )
        if live.get_services().records:
            live.export_bundle(destination)
        return live, live.incident

    def publish(self, destination: Path) -> TriageRun:
        summary = self._options.model_copy(update={"entries": tuple(self._entries)})
        with TemporaryDirectory(prefix=".summary-", dir=destination) as temporary:
            snapshot = Path(temporary) / "triage.json"
            snapshot.write_text(
                summary.model_dump_json(indent=2) + "\n", encoding="utf-8"
            )
            snapshot.replace(destination / "triage.json")
        return summary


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
    investigator: Investigator | None = None,
    bundle_input: bool = False,
    strip_content: bool = False,
    prioritize_services: Sequence[ServiceSelection] = (),
) -> TriageRun:
    """Replay recorded probe completions once Collector files have flushed."""
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    session = TriageSession(
        telemetry,
        failures=failures,
        recoveries=recoveries,
        max_gap=max_gap,
        window=window,
        max_queries=max_queries,
        timeout=timeout,
        investigator=investigator,
        bundle_input=bundle_input,
        strip_content=strip_content,
        prioritize_services=prioritize_services,
    )
    for outcome in outcomes:
        session.observe(outcome)
    with TemporaryDirectory(prefix=".triage-", dir=destination.parent) as temporary:
        staging = Path(temporary) / "output"
        staging.mkdir()
        for _ in session.investigate_ready(staging):
            pass
        summary = session.publish(staging)
        staging.rename(destination)
    return summary
