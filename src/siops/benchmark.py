"""Versioned benchmark inputs, prediction ledgers, and independent scoring."""

from collections import defaultdict
from itertools import combinations
from statistics import mean, median
from typing import Annotated, Literal, Self

from pydantic import Field, StringConstraints, model_validator

from siops.agent.investigation import InvestigationReport, Policy
from siops.agent.priorities import ServiceSelection
from siops.rca.engine import DetectorChoice, Investigation, RankerChoice
from siops.telemetry import ServiceId, Signal
from siops.telemetry.models import TelemetryModel, UtcTimestamp

Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9._-]{0,127}$")]
Count = Annotated[int, Field(strict=True, ge=0)]
Digest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class BenchmarkCase(TelemetryModel):
    id: Identifier
    incident_at: UtcTimestamp | None = None
    reference_end: UtcTimestamp | None = None


class ReplayCondition(TelemetryModel):
    name: Identifier
    mask_percent: Annotated[int, Field(strict=True, ge=0, le=100)] = 0
    seeds: Annotated[tuple[int, ...], Field(min_length=1)] = (0,)
    drop: tuple[Signal, ...] = ()

    @model_validator(mode="after")
    def _check_condition(self) -> Self:
        if len(set(self.seeds)) != len(self.seeds) or len(set(self.drop)) != len(
            self.drop
        ):
            raise ValueError("condition seeds and dropped signals must be unique")
        if self.mask_percent == 0 and len(self.seeds) > 1:
            raise ValueError("an unmasked condition takes one seed")
        return self


class AgentArm(TelemetryModel):
    name: Identifier
    mode: Literal["agent"]
    policy: Policy = Policy.FIXED
    priorities: tuple[ServiceSelection, ...] = ()
    preserve_metric_attributes: bool = False


class SnapshotArm(TelemetryModel):
    name: Identifier
    mode: Literal["snapshot"]
    detector: DetectorChoice = DetectorChoice.ROBUST
    ranker: RankerChoice = RankerChoice.ANOMALY


Arm = Annotated[AgentArm | SnapshotArm, Field(discriminator="mode")]


class BenchmarkManifest(TelemetryModel):
    schema_version: Literal["0.1"] = "0.1"
    cases: Annotated[tuple[BenchmarkCase, ...], Field(min_length=1)]
    conditions: Annotated[tuple[ReplayCondition, ...], Field(min_length=1)]
    arms: Annotated[tuple[Arm, ...], Field(min_length=1)]
    window_seconds: Annotated[int, Field(strict=True, ge=1, le=315_360_000)] = 60
    queries: Count = 5
    timeout_seconds: Annotated[float, Field(gt=0)] = 30

    @model_validator(mode="after")
    def _check_unique(self) -> Self:
        for values in (
            [case.id for case in self.cases],
            [condition.name for condition in self.conditions],
            [arm.name for arm in self.arms],
        ):
            if len(set(values)) != len(values):
                raise ValueError(
                    "case IDs, condition names and arm names must be unique"
                )
        return self


class QueryCost(TelemetryModel):
    ok: Count = 0
    empty: Count = 0
    unavailable: Count = 0
    errors: Count = 0
    records: Count = 0
    late: Count = 0

    @property
    def queries(self) -> int:
        return self.ok + self.empty + self.unavailable + self.errors


class Prediction(TelemetryModel):
    case_id: Identifier
    condition: Identifier
    seed: int
    arm: Identifier
    elapsed_seconds: Annotated[float, Field(ge=0)]
    cost: QueryCost
    report: InvestigationReport | Investigation

    @model_validator(mode="after")
    def _check_report(self) -> Self:
        services = self.ranking
        if len(set(services)) != len(services):
            raise ValueError("a prediction must rank each service at most once")
        if isinstance(self.report, InvestigationReport):
            if self.cost.queries != len(self.report.calls):
                raise ValueError("agent query cost must match the call audit")
            if not self.report.abstained and not services:
                raise ValueError("a non-abstaining agent must rank a service")
        return self

    @property
    def ranking(self) -> tuple[ServiceId, ...]:
        return tuple(candidate.service for candidate in self.report.candidates)

    @property
    def abstained(self) -> bool:
        if isinstance(self.report, InvestigationReport):
            return self.report.abstained
        return self.report.status == "insufficient_evidence"


class PredictionLedger(TelemetryModel):
    schema_version: Literal["0.1"] = "0.1"
    siops_version: str
    manifest: BenchmarkManifest
    bundles: dict[Identifier, dict[str, Digest]]
    predictions: tuple[Prediction, ...]

    @model_validator(mode="after")
    def _check_complete(self) -> Self:
        if set(self.bundles) != {case.id for case in self.manifest.cases}:
            raise ValueError("bundle fingerprints must match the benchmark cases")
        expected = {
            (case.id, condition.name, seed, arm.name)
            for case in self.manifest.cases
            for condition in self.manifest.conditions
            for seed in condition.seeds
            for arm in self.manifest.arms
        }
        arms = {arm.name: arm for arm in self.manifest.arms}
        for row in self.predictions:
            key = (row.case_id, row.condition, row.seed, row.arm)
            if key not in expected:
                raise ValueError(f"unexpected or duplicate prediction {key}")
            expected.remove(key)
            arm = arms[row.arm]
            if isinstance(arm, AgentArm):
                if (
                    not isinstance(row.report, InvestigationReport)
                    or row.report.policy != arm.policy
                    or row.cost.queries > self.manifest.queries
                ):
                    raise ValueError(f"invalid agent report for {key}")
            elif (
                not isinstance(row.report, Investigation)
                or row.report.detector != arm.detector
                or row.report.ranker != arm.ranker
            ):
                raise ValueError(f"invalid snapshot report for {key}")
        if expected:
            raise ValueError(
                f"missing predictions for {len(expected)} conditions and arms"
            )
        return self


class BenchmarkLabel(TelemetryModel):
    id: Identifier
    services: Annotated[tuple[ServiceId, ...], Field(min_length=1)]


class BenchmarkLabels(TelemetryModel):
    schema_version: Literal["0.1"] = "0.1"
    cases: Annotated[tuple[BenchmarkLabel, ...], Field(min_length=1)]


class BenchmarkSummary(TelemetryModel):
    condition: Identifier
    arm: Identifier
    observations: int
    top1: float
    mrr: float
    operational_top1: float
    coverage: float
    cost: QueryCost
    queries: int
    median_seconds: float


class PairedComparison(TelemetryModel):
    condition: Identifier
    baseline: Identifier
    challenger: Identifier
    delta_top1: float
    correct_to_incorrect: int
    incorrect_to_correct: int
    harmed_cases: tuple[Identifier, ...]
    rescued_cases: tuple[Identifier, ...]


class BenchmarkEvaluation(TelemetryModel):
    schema_version: Literal["0.1"] = "0.1"
    summaries: tuple[BenchmarkSummary, ...]
    comparisons: tuple[PairedComparison, ...]


def _summarize(
    condition: str, arm: str, rows: tuple[tuple[Prediction, int], ...]
) -> BenchmarkSummary:
    cost = QueryCost(
        ok=sum(row.cost.ok for row, _ in rows),
        empty=sum(row.cost.empty for row, _ in rows),
        unavailable=sum(row.cost.unavailable for row, _ in rows),
        errors=sum(row.cost.errors for row, _ in rows),
        records=sum(row.cost.records for row, _ in rows),
        late=sum(row.cost.late for row, _ in rows),
    )
    return BenchmarkSummary(
        condition=condition,
        arm=arm,
        observations=len(rows),
        top1=mean(rank == 1 for _, rank in rows),
        mrr=mean(1 / rank if rank else 0 for _, rank in rows),
        operational_top1=mean(rank == 1 and not row.abstained for row, rank in rows),
        coverage=mean(not row.abstained for row, _ in rows),
        cost=cost,
        queries=cost.queries,
        median_seconds=median(row.elapsed_seconds for row, _ in rows),
    )


def score_benchmark(
    ledger: PredictionLedger, labels: BenchmarkLabels
) -> BenchmarkEvaluation:
    """Score immutable prediction rows without replay dependencies or telemetry."""
    targets = {label.id: frozenset(label.services) for label in labels.cases}
    if len(targets) != len(labels.cases) or set(targets) != set(ledger.bundles):
        raise ValueError("labels must contain exactly one entry per benchmark case")
    grouped: dict[tuple[str, str], dict[tuple[str, int], tuple[Prediction, int]]] = (
        defaultdict(dict)
    )
    for row in ledger.predictions:
        rank = next(
            (
                rank
                for rank, candidate in enumerate(row.ranking, 1)
                if candidate in targets[row.case_id]
            ),
            0,
        )
        grouped[row.condition, row.arm][row.case_id, row.seed] = row, rank

    summaries = []
    comparisons = []
    for condition in ledger.manifest.conditions:
        for arm in ledger.manifest.arms:
            rows = grouped[condition.name, arm.name]
            summaries.append(_summarize(condition.name, arm.name, tuple(rows.values())))
        for first, second in combinations(ledger.manifest.arms, 2):
            baseline = grouped[condition.name, first.name]
            challenger = grouped[condition.name, second.name]
            harmed = []
            rescued = []
            for (case_id, seed), (_, rank) in baseline.items():
                alternative = challenger[case_id, seed][1]
                if rank == 1 and alternative != 1:
                    harmed.append(case_id)
                if rank != 1 and alternative == 1:
                    rescued.append(case_id)
            comparisons.append(
                PairedComparison(
                    condition=condition.name,
                    baseline=first.name,
                    challenger=second.name,
                    delta_top1=(len(rescued) - len(harmed)) / len(baseline),
                    correct_to_incorrect=len(harmed),
                    incorrect_to_correct=len(rescued),
                    harmed_cases=tuple(sorted(set(harmed))),
                    rescued_cases=tuple(sorted(set(rescued))),
                )
            )
    return BenchmarkEvaluation(
        summaries=tuple(summaries), comparisons=tuple(comparisons)
    )
