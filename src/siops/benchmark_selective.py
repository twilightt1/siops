"""Analyze deterministic score thresholds from saved predictions."""

from collections import Counter
from collections.abc import Iterable
from math import isfinite

from siops.agent.investigation import InvestigationReport, candidate_score_margin
from siops.benchmark import (
    AgentArm,
    BenchmarkLabels,
    Count,
    Identifier,
    PredictionLedger,
)
from siops.telemetry.models import TelemetryModel


class RiskCoveragePoint(TelemetryModel):
    min_score_margin: float
    answered: Count
    correct: Count
    coverage: float
    selective_risk: float | None
    operational_top1: float


class RiskCoverage(TelemetryModel):
    arm: Identifier
    condition: Identifier
    cases: Count
    observations: Count
    queries: Count
    points: tuple[RiskCoveragePoint, ...]


def risk_coverage(
    ledger: PredictionLedger,
    labels: BenchmarkLabels,
    *,
    arm: str,
    condition: str,
    thresholds: Iterable[float] = (),
) -> RiskCoverage:
    """Sweep abstention thresholds while preserving queries and native abstentions."""
    selected = next(
        (entry for entry in ledger.manifest.arms if entry.name == arm), None
    )
    if not isinstance(selected, AgentArm) or selected.reasoner is not None:
        raise ValueError("risk coverage requires a deterministic agent arm")
    if selected.min_score_margin:
        raise ValueError("risk coverage requires an arm with no minimum score margin")
    if condition not in {entry.name for entry in ledger.manifest.conditions}:
        raise ValueError(f"unknown benchmark condition {condition!r}")
    requested = set(thresholds)
    if any(not isfinite(threshold) or threshold < 0 for threshold in requested):
        raise ValueError("score margins must be finite and nonnegative")

    targets = labels.targets_for(ledger.bundles)
    counts: Counter[float] = Counter()
    hits: Counter[float] = Counter()
    observations = queries = 0
    for row in ledger.predictions:
        if (row.arm, row.condition) != (arm, condition):
            continue
        observations += 1
        queries += row.cost.queries
        if row.abstained:
            continue
        if not isinstance(row.report, InvestigationReport):
            raise ValueError("risk coverage requires an investigation report")
        margin = candidate_score_margin(row.report.candidates)
        if not isfinite(margin) or margin < 0:
            raise ValueError("candidate score margin must be finite and nonnegative")
        counts[margin] += 1
        hits[margin] += row.ranking[0] in targets[row.case_id]

    # Evaluate every attainable operating point, keeping tied margins together.
    # Descending thresholds allow one pass over the score groups.
    points = []
    margins = iter(sorted(counts, reverse=True))
    margin_or_end = next(margins, None)
    answered = correct = 0
    for threshold in sorted(requested or {0.0, *counts}, reverse=True):
        while margin_or_end is not None and margin_or_end >= threshold:
            answered += counts[margin_or_end]
            correct += hits[margin_or_end]
            margin_or_end = next(margins, None)
        points.append(
            RiskCoveragePoint(
                min_score_margin=threshold,
                answered=answered,
                correct=correct,
                coverage=answered / observations,
                selective_risk=(answered - correct) / answered if answered else None,
                operational_top1=correct / observations,
            )
        )
    return RiskCoverage(
        arm=arm,
        condition=condition,
        cases=len(targets),
        observations=observations,
        queries=queries,
        points=tuple(reversed(points)),
    )
