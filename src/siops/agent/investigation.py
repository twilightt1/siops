"""Deterministic adaptive and fixed investigation policies over audited tools."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from math import isfinite, log1p

from siops.rca.detectors import RobustDetector
from siops.rca.rankers import service_key
from siops.telemetry import (
    LogQuery,
    MetricQuery,
    ServiceId,
    Signal,
    TimeWindow,
    TraceQuery,
)
from siops.telemetry.models import TelemetryModel

from .evidence import EvidenceRef
from .tools import InvestigationTools, ToolBudgetExhausted, ToolCall, ToolExecutionError


class Policy(StrEnum):
    ADAPTIVE = "adaptive"
    COVERAGE = "coverage"
    FIXED = "fixed"


class StopReason(StrEnum):
    BUDGET = "budget_or_deadline"
    EXHAUSTED = "cells_exhausted"
    INSUFFICIENT = "insufficient_evidence"


class SupportedCandidate(TelemetryModel):
    service: ServiceId
    score: float
    evidence: tuple[EvidenceRef, ...]


class InvestigationReport(TelemetryModel):
    policy: Policy
    stop_reason: StopReason
    abstained: bool
    candidates: tuple[SupportedCandidate, ...]
    calls: tuple[ToolCall, ...]
    model_tokens: int = 0


@dataclass(frozen=True)
class _Task:
    service: ServiceId
    signal: Signal


def _change(
    before: int, during: int, reference: TimeWindow, incident: TimeWindow
) -> float:
    if before + during < 4:
        return 0.0
    reference_rate = 60 * before / (reference.end - reference.start).total_seconds()
    incident_rate = 60 * during / (incident.end - incident.start).total_seconds()
    return max(0.0, log1p(incident_rate) - log1p(reference_rate))


class Investigator:
    """Use measured changes for claims, and public priorities only for scheduling."""

    def __init__(
        self, policy: Policy = Policy.ADAPTIVE, *, record_limit: int = 12_000
    ) -> None:
        if record_limit < 1:
            raise ValueError("record limit must be positive")
        self.policy = policy
        self.record_limit = record_limit
        self._detector = RobustDetector()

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
        tasks = [_Task(service, signal) for signal in Signal for service in inventory]
        window = TimeWindow(start=reference.start, end=incident.end)
        scores: dict[ServiceId, dict[Signal, float]] = {}
        evidence: dict[ServiceId, list[EvidenceRef]] = {}
        visited: set[ServiceId] = set()
        coverage = min(len(inventory), (4 * tools.remaining_queries + 4) // 5)
        reason = StopReason.EXHAUSTED
        for _ in range(len(tasks)):
            if not tools.remaining_queries:
                reason = StopReason.BUDGET
                break
            if self.policy is Policy.COVERAGE and len(visited) < coverage:
                index = next(
                    i for i, task in enumerate(tasks) if task.service not in visited
                )
            else:
                index = self._select(tasks, scores)
            task = tasks.pop(index)
            visited.add(task.service)
            try:
                score, artifact = self._observe(
                    tools, task, window, reference, incident
                )
            except ToolBudgetExhausted:
                reason = StopReason.BUDGET
                break
            except ToolExecutionError:
                continue
            if score > 0:
                scores.setdefault(task.service, {})[task.signal] = score
                evidence.setdefault(task.service, []).append(artifact)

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
        if abstained and reason is StopReason.EXHAUSTED:
            reason = StopReason.INSUFFICIENT
        return InvestigationReport(
            policy=self.policy,
            stop_reason=reason,
            abstained=abstained,
            candidates=candidates,
            calls=tools.calls,
        )

    def _select(
        self, tasks: list[_Task], scores: dict[ServiceId, dict[Signal, float]]
    ) -> int:
        if self.policy is Policy.FIXED or not scores:
            return 0
        return max(
            range(len(tasks)),
            key=lambda index: sum(scores.get(tasks[index].service, {}).values()),
        )

    def _observe(
        self,
        tools: InvestigationTools,
        task: _Task,
        window: TimeWindow,
        reference: TimeWindow,
        incident: TimeWindow,
    ) -> tuple[float, EvidenceRef]:
        if task.signal is Signal.METRICS:
            observation = tools.query_metrics(
                MetricQuery(
                    window=window, service=task.service, limit=self.record_limit
                )
            )
            if observation.result.truncated:
                return 0.0, observation.evidence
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
            return (anomaly.score if anomaly is not None else 0.0), observation.evidence
        if task.signal is Signal.LOGS:
            logs = tools.search_logs(
                LogQuery(
                    window=window,
                    service=task.service,
                    contains="error",
                    limit=self.record_limit,
                )
            )
            if logs.result.truncated:
                return 0.0, logs.evidence
            return _change(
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
            ), logs.evidence
        traces = tools.get_traces(
            TraceQuery(window=window, service=task.service, limit=self.record_limit)
        )
        if traces.result.truncated:
            return 0.0, traces.evidence
        return _change(
            sum(reference.contains(record.start) for record in traces.result.records),
            sum(incident.contains(record.start) for record in traces.result.records),
            reference,
            incident,
        ), traces.evidence
