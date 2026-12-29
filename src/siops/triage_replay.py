"""Rerun a saved alert with its recorded deterministic investigation settings."""

from dataclasses import replace
from pathlib import Path
from typing import Literal

from siops.agent.evidence import EvidenceStore
from siops.agent.investigation import InvestigationReport, Investigator
from siops.agent.priorities import resolve_priorities
from siops.agent.tools import InvestigationTools
from siops.telemetry.models import TelemetryModel
from siops.telemetry.replay import ReplayReader
from siops.verification import read_triage_run

Difference = Literal["calls", "candidates", "summary"]


class AlertReplay(TelemetryModel):
    incident_id: str
    status: Literal["matched", "different"]
    differences: tuple[Difference, ...]
    investigation: InvestigationReport


def replay_triage_alert(run_dir: Path, incident_id: str, evidence: Path) -> AlertReplay:
    """Compare the new ledger and ranking with a captured alert's original report."""
    run = read_triage_run(run_dir)
    entry = next(
        (entry for entry in run.entries if entry.incident_id == incident_id), None
    )
    if entry is None:
        raise ValueError(f"unknown triage alert: {incident_id}")
    original = entry.investigation
    if original is None:
        raise ValueError(f"the alert was not investigated: {incident_id}")
    settings = entry.replay_settings
    if (
        settings is None
        or original.reference is None
        or original.incident is None
        or original.scheduler is not None
    ):
        raise ValueError(
            "the original replay settings are unavailable. Run siops agent on the bundle for a new investigation"
        )

    bundle = run_dir / incident_id / "bundle"
    if bundle.is_symlink():
        raise ValueError("the alert bundle must be a local directory")
    reader = ReplayReader.from_bundle(bundle, as_of=original.incident.end)
    if (
        reader.incident.incident_id != incident_id
        or reader.incident.observation_start != entry.window.start
        or reader.incident.observation_end != entry.window.end
        or original.reference.start != entry.window.start
        or original.reference.end != entry.alert.detected_at
        or original.incident.start != entry.alert.detected_at
        or original.incident.end != entry.window.end
    ):
        raise ValueError(
            "the replay bundle and saved investigation must match the alert window"
        )

    services = reader.get_services().records
    if not services:
        raise ValueError("the alert bundle has no service inventory")
    priorities = resolve_priorities(settings.priorities, services)
    evidence = evidence.absolute()
    if evidence.resolve().is_relative_to(run_dir.resolve()):
        raise ValueError("write replay evidence outside the original run")
    evidence.mkdir()
    tools = InvestigationTools(
        reader,
        reader.incident,
        services,
        EvidenceStore(evidence, create=False),
        max_queries=run.max_queries,
        timeout_seconds=run.timeout_seconds,
        as_of=original.incident.end,
    )
    report = Investigator(
        original.policy,
        preserve_metric_attributes=settings.preserve_metric_attributes,
        record_limit=settings.record_limit,
        explore_services=original.explore_services,
        min_score_margin=original.min_score_margin,
        log_contains=original.log_contains,
    ).run(
        tools,
        services,
        reference=original.reference,
        incident=original.incident,
        priorities=priorities,
    )

    differences: list[Difference] = []
    if tuple(replace(call, elapsed_seconds=0) for call in original.calls) != tuple(
        replace(call, elapsed_seconds=0) for call in report.calls
    ):
        differences.append("calls")
    if original.candidates != report.candidates:
        differences.append("candidates")
    summary_fields = {"calls", "candidates"}
    if original.model_dump(exclude=summary_fields) != report.model_dump(
        exclude=summary_fields
    ):
        differences.append("summary")
    return AlertReplay(
        incident_id=incident_id,
        status="different" if differences else "matched",
        differences=tuple(differences),
        investigation=report,
    )
