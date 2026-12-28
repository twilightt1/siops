"""Trace dependency reconstruction and candidate ordering."""

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from siops.telemetry import ServiceId, TraceSpan


def service_key(service: ServiceId) -> tuple[str, str, str]:
    return service.name, service.namespace or "", service.environment or ""


@dataclass(frozen=True)
class Dependency:
    caller: ServiceId
    callee: ServiceId
    calls: int


def build_dependencies(spans: Iterable[TraceSpan]) -> tuple[Dependency, ...]:
    indexed = {(span.trace_id, span.span_id): span for span in spans}
    calls: Counter[tuple[ServiceId, ServiceId]] = Counter()
    for span in indexed.values():
        parent = (
            indexed.get((span.trace_id, span.parent_span_id))
            if span.parent_span_id
            else None
        )
        if parent is not None and parent.service != span.service:
            calls[parent.service, span.service] += 1
    return tuple(
        Dependency(caller, callee, n)
        for (caller, callee), n in sorted(
            calls.items(), key=lambda item: tuple(map(service_key, item[0]))
        )
    )


class Ranker(Protocol):
    name: str

    def score(
        self,
        anomalies: Mapping[ServiceId, float],
        dependencies: Sequence[Dependency],
        *,
        onsets: Mapping[ServiceId, datetime] | None = None,
    ) -> dict[ServiceId, float]: ...


class AnomalyRanker:
    name = "anomaly"

    def score(
        self,
        anomalies: Mapping[ServiceId, float],
        dependencies: Sequence[Dependency],
        *,
        onsets: Mapping[ServiceId, datetime] | None = None,
    ) -> dict[ServiceId, float]:
        return dict(anomalies)


class TemporalRanker:
    name = "temporal"

    def score(
        self,
        anomalies: Mapping[ServiceId, float],
        dependencies: Sequence[Dependency],
        *,
        onsets: Mapping[ServiceId, datetime] | None = None,
    ) -> dict[ServiceId, float]:
        """Favor earlier sustained changes among services with anomaly evidence."""
        observed = {
            service: stamp
            for service, stamp in (onsets or {}).items()
            if anomalies.get(service, 0) > 0
        }
        if not observed:
            return dict(anomalies)
        start, end = min(observed.values()), max(observed.values())
        span = max((end - start).total_seconds(), 1)
        return {
            service: score
            * (1 + 0.5 * (end - observed[service]).total_seconds() / span)
            if service in observed
            else score
            for service, score in anomalies.items()
        }


class GraphRanker:
    name = "graph"

    def score(
        self,
        anomalies: Mapping[ServiceId, float],
        dependencies: Sequence[Dependency],
        *,
        onsets: Mapping[ServiceId, datetime] | None = None,
    ) -> dict[ServiceId, float]:
        """Diffuse anomaly evidence from callers to observed downstream candidates."""
        total = sum(anomalies.values())
        if not total:
            return dict(anomalies)
        prior = {service: score / total for service, score in anomalies.items()}
        neighbors: dict[ServiceId, list[Dependency]] = defaultdict(list)
        for edge in dependencies:
            if edge.caller in prior and edge.callee in prior:
                neighbors[edge.caller].append(edge)
        weights = {
            service: sum(edge.calls for edge in edges)
            for service, edges in neighbors.items()
        }
        state = prior
        for _ in range(20):
            scores = {service: 0.65 * score for service, score in prior.items()}
            for service, score in state.items():
                if service in neighbors:
                    for edge in neighbors[service]:
                        scores[edge.callee] += (
                            0.35 * score * edge.calls / weights[service]
                        )
                else:
                    scores[service] += 0.35 * score
            state = scores
        return state
