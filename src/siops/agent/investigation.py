"""Deterministic adaptive and fixed investigation policies over audited tools."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from math import isfinite, log, log1p
from types import MappingProxyType
from typing import Annotated

from pydantic import Field

from siops.rca.detectors import RobustDetector
from siops.rca.rankers import service_key
from siops.telemetry import (
    Availability,
    LogQuery,
    LogRecord,
    MetricPoint,
    MetricQuery,
    ServiceId,
    Signal,
    TimeWindow,
    TraceQuery,
    TraceSpan,
)
from siops.telemetry.models import NonEmptyText, TelemetryModel
from siops.telemetry.reader import LogSubstring

from .evidence import EvidenceRef
from .scheduling import QueryCell, QueryObservation, QueryScheduler, SchedulingContext
from .tools import (
    InvestigationTools,
    Observation,
    ToolBudgetExhausted,
    ToolCall,
    ToolExecutionError,
)

DEFAULT_LOG_CONTAINS = "error"


class Policy(StrEnum):
    ADAPTIVE = "adaptive"
    COVERAGE = "coverage"
    FIXED = "fixed"
    TRACE_CHALLENGER = "trace-challenger"
    TRACE_FALLBACK = "trace-fallback"


class StopReason(StrEnum):
    BUDGET = "budget_or_deadline"
    EXHAUSTED = "cells_exhausted"
    INSUFFICIENT = "insufficient_evidence"


class SupportedCandidate(TelemetryModel):
    service: ServiceId
    score: float
    evidence: tuple[EvidenceRef, ...]


def candidate_score_margin(candidates: Sequence[SupportedCandidate]) -> float:
    # A nomination with no runner-up has a baseline score of zero.
    if not candidates:
        return 0.0
    runner_up = candidates[1].score if len(candidates) > 1 else 0.0
    return candidates[0].score - runner_up


class InvestigationReport(TelemetryModel):
    policy: Policy
    stop_reason: StopReason
    abstained: bool
    candidates: tuple[SupportedCandidate, ...]
    calls: tuple[ToolCall, ...]
    model_tokens: int = 0
    explore_services: Annotated[int, Field(strict=True, ge=0)] = 0
    min_score_margin: Annotated[float, Field(ge=0)] = 0.0
    log_contains: LogSubstring | None = DEFAULT_LOG_CONTAINS
    scheduler: NonEmptyText | None = None
    reference: TimeWindow | None = None
    incident: TimeWindow | None = None


@dataclass(frozen=True)
class _ObservationScore:
    value: float
    response: Observation[MetricPoint] | Observation[LogRecord] | Observation[TraceSpan]
    raw_metric: float | None = None

    def summarize(
        self, reference: TimeWindow, incident: TimeWindow
    ) -> QueryObservation:
        result = self.response.result
        times = tuple(
            record.start if isinstance(record, TraceSpan) else record.timestamp
            for record in result.records
        )
        return QueryObservation(
            records=len(times),
            reference_records=sum(reference.contains(time) for time in times),
            incident_records=sum(incident.contains(time) for time in times),
            latest_at=max(times, default=None),
            truncated=result.truncated,
        )


def _change(
    before: int, during: int, reference: TimeWindow, incident: TimeWindow
) -> float:
    if before + during < 4:
        return 0.0
    reference_rate = 60 * before / (reference.end - reference.start).total_seconds()
    incident_rate = 60 * during / (incident.end - incident.start).total_seconds()
    return max(0.0, log1p(incident_rate) - log1p(reference_rate))


def _trace_error_gain(
    spans: Sequence[TraceSpan], reference: TimeWindow, incident: TimeWindow
) -> float:
    def counts(window: TimeWindow) -> tuple[int, int]:
        observed = {span.trace_id for span in spans if window.contains(span.start)}
        errors = {
            span.trace_id
            for span in spans
            if window.contains(span.start)
            and span.attributes.get("otel.status_code") == "ERROR"
        }
        return len(observed), len(errors)

    before, before_error = counts(reference)
    during, during_error = counts(incident)
    if min(before, during) < 4 or during_error * before <= before_error * during:
        return 0.0
    prior = log((before_error + 1) / (before - before_error + 1))
    observed = log((during_error + 1) / (during - during_error + 1))
    return max(0.0, observed - prior)


class Investigator:
    """Use measured changes for claims, and public priorities only for scheduling."""

    def __init__(
        self,
        policy: Policy = Policy.ADAPTIVE,
        *,
        record_limit: int = 12_000,
        preserve_metric_attributes: bool = False,
        explore_services: int | None = None,
        min_score_margin: float = 0.0,
        log_contains: str | None = DEFAULT_LOG_CONTAINS,
        scheduler: QueryScheduler | None = None,
    ) -> None:
        if record_limit < 1:
            raise ValueError("record limit must be positive")
        if explore_services is not None and explore_services < 0:
            raise ValueError("explore_services must be nonnegative")
        self.policy = policy
        self.explore_services = explore_services
        if not isfinite(min_score_margin) or min_score_margin < 0:
            raise ValueError("min_score_margin must be finite and nonnegative")
        self.min_score_margin = min_score_margin
        if log_contains == "":
            raise ValueError("log_contains must be a nonempty substring or None")
        self.log_contains = log_contains
        if scheduler is not None and (
            not scheduler.name or scheduler.name != scheduler.name.strip()
        ):
            raise ValueError(
                "scheduler requires a nonempty name without surrounding whitespace"
            )
        self.scheduler = scheduler
        self.record_limit = record_limit
        self._detector = RobustDetector(preserve_attributes=preserve_metric_attributes)
        self._raw_detector = RobustDetector()

    @property
    def preserve_metric_attributes(self) -> bool:
        return self._detector.preserve_attributes

    @property
    def _uses_trace_error_evidence(self) -> bool:
        return self.policy in (Policy.TRACE_CHALLENGER, Policy.TRACE_FALLBACK)

    def run(
        self,
        tools: InvestigationTools,
        services: Iterable[ServiceId],
        *,
        reference: TimeWindow,
        incident: TimeWindow,
        priorities: Mapping[ServiceId, float] | None = None,
    ) -> InvestigationReport:
        if reference.end > incident.start:
            raise ValueError("reference window overlaps the incident")
        priorities = priorities if priorities is not None else {}
        if any(not isfinite(score) or score < 0 for score in priorities.values()):
            raise ValueError("priorities must be finite and nonnegative")
        inventory = sorted(
            set(services), key=lambda s: (-priorities.get(s, 0), service_key(s))
        )
        tasks = [
            QueryCell(service, signal) for signal in Signal for service in inventory
        ]
        window = TimeWindow(start=reference.start, end=incident.end)
        scores: dict[ServiceId, dict[Signal, float]] = {}
        raw_scores: dict[ServiceId, float] = {}
        evidence: dict[ServiceId, list[EvidenceRef]] = {}
        observations: dict[QueryCell, QueryObservation] = {}
        budget = tools.remaining_queries
        exploration = self.explore_services
        if exploration is None:
            exploration = (4 * budget + 4) // 5 if self.policy is Policy.COVERAGE else 0
        exploration = min(exploration, len(inventory), budget)
        reason = StopReason.EXHAUSTED
        for step in range(len(tasks)):
            if not tools.remaining_queries:
                reason = StopReason.BUDGET
                break
            if step < exploration:
                index = 0
            else:
                custom_index = self._scheduled_index(
                    tasks, scores, tools, observations, reference, incident
                )
                if custom_index is not None:
                    index = custom_index
                elif self._uses_trace_error_evidence and tools.remaining_queries == 1:
                    index = self._trace_followup(tasks, raw_scores, tools.calls)
                else:
                    index = self._select(tasks, scores)
            task = tasks.pop(index)
            try:
                observation = self._observe(tools, task, window, reference, incident)
            except ToolBudgetExhausted:
                reason = StopReason.BUDGET
                break
            except ToolExecutionError:
                continue
            if self.scheduler is not None:
                observations[task] = observation.summarize(reference, incident)
            if observation.raw_metric is not None:
                raw_scores[task.service] = observation.raw_metric
            if observation.value > 0:
                scores.setdefault(task.service, {})[task.signal] = observation.value
                evidence.setdefault(task.service, []).append(
                    observation.response.evidence
                )

        candidates = tuple(
            sorted(
                (
                    SupportedCandidate(
                        service=service,
                        score=sum(parts.values()),
                        evidence=tuple(evidence[service]),
                    )
                    for service, parts in scores.items()
                ),
                key=lambda candidate: (
                    -candidate.score,
                    service_key(candidate.service),
                ),
            )
        )
        abstained = not candidates or (
            len(candidates) > 1 and candidates[0].score == candidates[1].score
        )
        if self.min_score_margin:
            abstained = (
                abstained or candidate_score_margin(candidates) < self.min_score_margin
            )
        if abstained and reason is StopReason.EXHAUSTED:
            reason = StopReason.INSUFFICIENT
        return InvestigationReport(
            policy=self.policy,
            stop_reason=reason,
            abstained=abstained,
            candidates=candidates,
            calls=tools.calls,
            explore_services=exploration,
            min_score_margin=self.min_score_margin,
            log_contains=self.log_contains,
            scheduler=self.scheduler.name if self.scheduler is not None else None,
            reference=reference,
            incident=incident,
        )

    def _scheduled_index(
        self,
        tasks: list[QueryCell],
        scores: dict[ServiceId, dict[Signal, float]],
        tools: InvestigationTools,
        observations: dict[QueryCell, QueryObservation],
        reference: TimeWindow,
        incident: TimeWindow,
    ) -> int | None:
        if self.scheduler is None:
            return None
        choice = self.scheduler.choose(
            SchedulingContext(
                incident_id=tools.incident_id,
                remaining_cells=tuple(tasks),
                calls=tools.calls,
                scores=MappingProxyType(
                    {
                        service: sum(observations.values())
                        for service, observations in scores.items()
                    }
                ),
                remaining_queries=tools.remaining_queries,
                observations=MappingProxyType(observations.copy()),
                reference=reference,
                incident=incident,
            )
        )
        if choice is None:
            return None
        try:
            return tasks.index(choice)
        except ValueError:
            raise ValueError(
                "scheduler selected a cell outside the remaining query plan"
            ) from None

    def _select(
        self, tasks: list[QueryCell], scores: dict[ServiceId, dict[Signal, float]]
    ) -> int:
        if self.policy is Policy.FIXED or self._uses_trace_error_evidence or not scores:
            return 0
        return max(
            range(len(tasks)),
            key=lambda index: sum(scores.get(tasks[index].service, {}).values()),
        )

    def _trace_followup(
        self,
        tasks: list[QueryCell],
        raw_scores: dict[ServiceId, float],
        calls: tuple[ToolCall, ...],
    ) -> int:
        unqueried = {
            task.service: index
            for index, task in enumerate(tasks)
            if task.signal is Signal.TRACES
        }
        if self.policy is Policy.TRACE_FALLBACK:
            denied_metrics = {
                call.service
                for call in calls
                if call.signal is Signal.METRICS
                and call.status == Availability.UNAVAILABLE
            }
            if len(denied_metrics) == 1:
                (service,) = denied_metrics
                if service in unqueried:
                    return unqueried[service]
        if len(raw_scores) < 2:
            return 0
        challenger = sorted(
            raw_scores, key=lambda service: (-raw_scores[service], service_key(service))
        )[1]
        return unqueried.get(challenger, 0)

    def _observe(
        self,
        tools: InvestigationTools,
        task: QueryCell,
        window: TimeWindow,
        reference: TimeWindow,
        incident: TimeWindow,
    ) -> _ObservationScore:
        if task.signal is Signal.METRICS:
            observation = tools.query_metrics(
                MetricQuery(
                    window=window, service=task.service, limit=self.record_limit
                )
            )
            if observation.result.truncated:
                return _ObservationScore(0.0, observation)
            before = [
                point
                for point in observation.result.records
                if reference.contains(point.timestamp)
            ]
            during = [
                point
                for point in observation.result.records
                if incident.contains(point.timestamp)
            ]
            anomaly = self._detector.score(before, during)
            raw = None
            if self._uses_trace_error_evidence:
                raw = (
                    self._raw_detector.score(before, during)
                    if self._detector.preserve_attributes
                    else anomaly
                )
            return _ObservationScore(
                anomaly.score if anomaly is not None else 0.0,
                observation,
                raw.score if raw is not None else None,
            )
        if task.signal is Signal.LOGS:
            logs = tools.search_logs(
                LogQuery(
                    window=window,
                    service=task.service,
                    contains=self.log_contains,
                    limit=self.record_limit,
                )
            )
            if logs.result.truncated:
                return _ObservationScore(0.0, logs)
            value = _change(
                sum(
                    reference.contains(record.timestamp)
                    for record in logs.result.records
                ),
                sum(
                    incident.contains(record.timestamp)
                    for record in logs.result.records
                ),
                reference,
                incident,
            )
            return _ObservationScore(value, logs)
        traces = tools.get_traces(
            TraceQuery(window=window, service=task.service, limit=self.record_limit)
        )
        if traces.result.truncated:
            return _ObservationScore(0.0, traces)
        if self._uses_trace_error_evidence:
            value = _trace_error_gain(traces.result.records, reference, incident)
            return _ObservationScore(value, traces)
        value = _change(
            sum(reference.contains(record.start) for record in traces.result.records),
            sum(incident.contains(record.start) for record in traces.result.records),
            reference,
            incident,
        )
        return _ObservationScore(value, traces)
