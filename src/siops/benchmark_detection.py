"""Score completed alert runs against evaluator-only incident windows."""

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Mapping
from datetime import timedelta
from statistics import median
from typing import Literal, Self

from pydantic import model_validator

from siops.benchmark import Identifier
from siops.telemetry import ServiceId, TimeWindow
from siops.telemetry.models import TelemetryModel
from siops.triage import TriageEntry, TriageRun


class MonitorExposure(TelemetryModel):
    monitor: ServiceId
    window: TimeWindow


class LabeledIncident(TelemetryModel):
    id: Identifier
    monitor: ServiceId
    window: TimeWindow
    culprits: tuple[ServiceId, ...]


def _incident_timelines(
    incidents: tuple[LabeledIncident, ...],
) -> dict[ServiceId, list[LabeledIncident]]:
    grouped: dict[ServiceId, list[LabeledIncident]] = defaultdict(list)
    for incident in sorted(incidents, key=lambda item: item.window.start):
        grouped[incident.monitor].append(incident)
    return grouped


class LabeledTriageRun(TelemetryModel):
    id: Identifier
    exposure: tuple[MonitorExposure, ...]
    incidents: tuple[LabeledIncident, ...] = ()

    @model_validator(mode="after")
    def _check_windows(self) -> Self:
        exposures = {item.monitor: item.window for item in self.exposure}
        if not exposures or len(exposures) != len(self.exposure):
            raise ValueError("each run needs one exposure per monitored service")
        if len({item.id for item in self.incidents}) != len(self.incidents):
            raise ValueError("duplicate incident label ID")
        for incident in self.incidents:
            exposure = exposures.get(incident.monitor)
            if exposure is None or (
                incident.window.start < exposure.start
                or incident.window.end > exposure.end
            ):
                raise ValueError("incident must be inside its monitor's exposure")
            if not incident.culprits or len(set(incident.culprits)) != len(
                incident.culprits
            ):
                raise ValueError("incident needs one or more distinct culprit services")
        for timeline in _incident_timelines(self.incidents).values():
            if any(
                a.window.end > b.window.start for a, b in zip(timeline, timeline[1:])
            ):
                raise ValueError(
                    "labeled incidents must not overlap for the same monitor"
                )
        return self


class TriageLabels(TelemetryModel):
    schema_version: Literal["0.1"] = "0.1"
    runs: tuple[LabeledTriageRun, ...]

    @model_validator(mode="after")
    def _check_run_ids(self) -> Self:
        if not self.runs or len({item.id for item in self.runs}) != len(self.runs):
            raise ValueError("supply one or more uniquely labeled runs")
        return self


class IncidentOutcome(TelemetryModel):
    incident: Identifier
    alert: str | None = None
    delay_seconds: float | None = None
    status: str | None = None
    answered: bool = False
    rank: int | None = None


class RunOutcomes(TelemetryModel):
    run: Identifier
    incidents: tuple[IncidentOutcome, ...]
    negative_seconds: float
    negative_alerts: tuple[str, ...]
    duplicate_alerts: tuple[str, ...]


class TriageEvaluation(TelemetryModel):
    schema_version: Literal["0.1"] = "0.1"
    detected: int
    missed: int
    false_alerts: int
    duplicate_alerts: int
    detection_precision: float | None
    detection_recall: float | None
    detection_f1: float | None
    median_delay_seconds: float | None
    negative_exposure_hours: float
    false_alerts_per_negative_hour: float | None
    answered: int
    correct_top1: int
    top1: float | None
    mrr: float | None
    top1_given_detection: float | None
    runs: tuple[RunOutcomes, ...]


def _score_run(run: TriageRun, labels: LabeledTriageRun) -> RunOutcomes:
    exposures = {item.monitor: item.window for item in labels.exposure}
    timelines = _incident_timelines(labels.incidents)
    starts = {
        monitor: [incident.window.start for incident in timeline]
        for monitor, timeline in timelines.items()
    }
    matches: dict[str, TriageEntry] = {}
    negative = []
    duplicates = []
    for entry in sorted(run.entries, key=lambda item: item.alert.detected_at):
        alert = entry.alert
        exposure = exposures.get(alert.service)
        if exposure is None or not exposure.start <= alert.detected_at <= exposure.end:
            raise ValueError(
                f"alert outside labeled monitor exposure in run {labels.id}"
            )
        index = bisect_right(starts.get(alert.service, []), alert.detected_at) - 1
        if index < 0:
            negative.append(entry.incident_id)
            continue
        incident = timelines[alert.service][index]
        if not incident.window.contains(alert.detected_at):
            negative.append(entry.incident_id)
        elif incident.id in matches:
            duplicates.append(entry.incident_id)
        else:
            matches[incident.id] = entry

    outcomes = []
    for incident in labels.incidents:
        match = matches.get(incident.id)
        if match is None:
            outcomes.append(IncidentOutcome(incident=incident.id))
            continue
        investigation = match.investigation
        ranking = (
            tuple(candidate.service for candidate in investigation.candidates)
            if investigation and not investigation.abstained
            else ()
        )
        rank = next(
            (i for i, service in enumerate(ranking, 1) if service in incident.culprits),
            None,
        )
        outcomes.append(
            IncidentOutcome(
                incident=incident.id,
                alert=match.incident_id,
                delay_seconds=(
                    match.alert.detected_at - incident.window.start
                ).total_seconds(),
                status=match.status,
                answered=bool(ranking),
                rank=rank,
            )
        )
    observed = sum(
        (window.end - window.start for window in exposures.values()), timedelta()
    )
    positive = sum(
        (item.window.end - item.window.start for item in labels.incidents), timedelta()
    )
    return RunOutcomes(
        run=labels.id,
        incidents=tuple(outcomes),
        negative_seconds=(observed - positive).total_seconds(),
        negative_alerts=tuple(negative),
        duplicate_alerts=tuple(duplicates),
    )


def _ratio(numerator: float, denominator: float) -> float | None:
    return numerator / denominator if denominator else None


def score_triage_runs(
    runs: Mapping[str, TriageRun], labels: TriageLabels
) -> TriageEvaluation:
    """Score detection and operational RCA without opening incident bundles."""
    if set(runs) != {item.id for item in labels.runs}:
        raise ValueError("triage runs must match the evaluator's run IDs")
    scored = tuple(_score_run(runs[label.id], label) for label in labels.runs)
    outcomes = [incident for run in scored for incident in run.incidents]
    delays = [item.delay_seconds for item in outcomes if item.delay_seconds is not None]
    detected = len(delays)
    missed = len(outcomes) - detected
    negative = sum(len(item.negative_alerts) for item in scored)
    duplicates = sum(len(item.duplicate_alerts) for item in scored)
    false = negative + duplicates
    hours = sum(item.negative_seconds for item in scored) / 3600
    correct = sum(item.rank == 1 for item in outcomes)
    return TriageEvaluation(
        detected=detected,
        missed=missed,
        false_alerts=false,
        duplicate_alerts=duplicates,
        detection_precision=_ratio(detected, detected + false),
        detection_recall=_ratio(detected, len(outcomes)),
        detection_f1=_ratio(2 * detected, 2 * detected + false + missed),
        median_delay_seconds=median(delays) if delays else None,
        negative_exposure_hours=hours,
        false_alerts_per_negative_hour=_ratio(negative, hours),
        answered=sum(item.answered for item in outcomes),
        correct_top1=correct,
        top1=_ratio(correct, len(outcomes)),
        mrr=_ratio(sum(1 / item.rank for item in outcomes if item.rank), len(outcomes)),
        top1_given_detection=_ratio(correct, detected),
        runs=scored,
    )
