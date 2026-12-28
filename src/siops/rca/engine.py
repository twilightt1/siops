"""Offline RCA orchestration through the shared telemetry contract."""

from datetime import datetime
from enum import StrEnum
from typing import Literal

from siops.telemetry import (
    Availability,
    MetricQuery,
    ServiceId,
    TelemetryReader,
    TimeWindow,
    TraceQuery,
)
from siops.telemetry.models import TelemetryModel

from .detectors import (
    Anomaly,
    Detector,
    IsolationForestDetector,
    MetricShift,
    RobustDetector,
)
from .rankers import (
    AnomalyRanker,
    Dependency,
    GraphRanker,
    Ranker,
    TemporalRanker,
    build_dependencies,
    service_key,
)


class DetectorChoice(StrEnum):
    ROBUST = "robust"
    ISOLATION_FOREST = "isolation-forest"


class RankerChoice(StrEnum):
    ANOMALY = "anomaly"
    GRAPH = "graph"
    TEMPORAL = "temporal"


def make_engine(detector: DetectorChoice, ranker: RankerChoice) -> "RCAEngine":
    model = (
        IsolationForestDetector()
        if detector is DetectorChoice.ISOLATION_FOREST
        else RobustDetector()
    )
    rankers: dict[RankerChoice, type[Ranker]] = {
        RankerChoice.ANOMALY: AnomalyRanker,
        RankerChoice.GRAPH: GraphRanker,
        RankerChoice.TEMPORAL: TemporalRanker,
    }
    return RCAEngine(model, rankers[ranker]())


class Candidate(TelemetryModel):
    service: ServiceId
    score: float
    anomaly_score: float
    onset: datetime | None
    metric_shifts: tuple[MetricShift, ...]


class Investigation(TelemetryModel):
    status: Literal["ranked", "insufficient_evidence"]
    detector: str
    ranker: str
    reference: TimeWindow
    incident: TimeWindow
    candidates: tuple[Candidate, ...]
    skipped_services: tuple[ServiceId, ...]
    dependencies: tuple[Dependency, ...]
    metrics_truncated: bool
    trace_status: Availability
    traces_truncated: bool


class RCAEngine:
    def __init__(
        self, detector: Detector | None = None, ranker: Ranker | None = None
    ) -> None:
        self.detector = detector if detector is not None else RobustDetector()
        self.ranker = ranker if ranker is not None else AnomalyRanker()

    def investigate(
        self,
        reader: TelemetryReader,
        *,
        reference: TimeWindow,
        incident: TimeWindow,
        metric_limit: int = 12_000,
        trace_limit: int = 20_000,
    ) -> Investigation:
        """Score services with measured metrics before propagating graph evidence."""
        if reference.end > incident.start:
            raise ValueError(
                "reference window must end before or at the incident start"
            )
        if metric_limit < 1 or trace_limit < 1:
            raise ValueError("record limits must be positive")
        services = sorted(set(reader.get_services().records), key=service_key)
        diagnostics: dict[ServiceId, Anomaly] = {}
        skipped = []
        truncated = False
        for service in services:
            baseline = reader.query_metrics(
                MetricQuery(window=reference, service=service, limit=metric_limit)
            )
            observed = reader.query_metrics(
                MetricQuery(window=incident, service=service, limit=metric_limit)
            )
            truncated = truncated or baseline.truncated or observed.truncated
            anomaly = self.detector.score(baseline.records, observed.records)
            if anomaly is None:
                skipped.append(service)
            else:
                diagnostics[service] = anomaly

        traces = reader.get_traces(TraceQuery(window=incident, limit=trace_limit))
        edges = build_dependencies(traces.records)
        onsets: dict[ServiceId, datetime] = {}
        for service, value in diagnostics.items():
            onset = min(
                (shift.onset for shift in value.shifts if shift.onset is not None),
                default=None,
            )
            if onset is not None:
                onsets[service] = onset
        scores = self.ranker.score(
            {service: value.score for service, value in diagnostics.items()},
            edges,
            onsets=onsets,
        )
        ordered = (
            sorted(scores, key=lambda service: (-scores[service], service_key(service)))
            if any(scores.values())
            else []
        )
        return Investigation(
            status="ranked" if ordered else "insufficient_evidence",
            detector=self.detector.name,
            ranker=self.ranker.name,
            reference=reference,
            incident=incident,
            candidates=tuple(
                Candidate(
                    service=service,
                    score=scores[service],
                    anomaly_score=diagnostics[service].score,
                    onset=onsets.get(service),
                    metric_shifts=diagnostics[service].shifts,
                )
                for service in ordered
            ),
            skipped_services=tuple(skipped),
            dependencies=edges,
            metrics_truncated=truncated,
            trace_status=traces.status,
            traces_truncated=traces.truncated,
        )
