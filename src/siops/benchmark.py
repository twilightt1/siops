"""Versioned benchmark inputs, prediction ledgers, and independent scoring."""

from collections import Counter, defaultdict
from collections.abc import Collection
from itertools import combinations
from random import Random
from statistics import mean, median, quantiles
from typing import Annotated, Literal, Self

from pydantic import (
    Field,
    SerializerFunctionWrapHandler,
    StringConstraints,
    model_serializer,
    model_validator,
)

from siops.agent.investigation import DEFAULT_LOG_CONTAINS, InvestigationReport, Policy
from siops.agent.priorities import ServiceSelection
from siops.agent.reasoning import OllamaModelIdentity, ReasonedConclusion, ReasoningMode
from siops.rca.engine import DetectorChoice, Investigation, RankerChoice
from siops.telemetry import Availability, ServiceId, Signal
from siops.telemetry.missing import MaskMode
from siops.telemetry.models import NonEmptyText, TelemetryModel, UtcTimestamp
from siops.telemetry.reader import LogSubstring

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
    queries: Count | None = None
    mask_mode: MaskMode = MaskMode.CELLS
    delay_seconds: dict[Signal, Count] = Field(default_factory=dict)

    def query_budget(self, default: int) -> int:
        return default if self.queries is None else self.queries

    @model_serializer(mode="wrap")
    def _serialize_condition(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, object]:
        values: dict[str, object] = handler(self)
        if self.queries is None:
            values.pop("queries", None)
        if self.mask_mode is MaskMode.CELLS:
            values.pop("mask_mode", None)
        if not self.delay_seconds:
            values.pop("delay_seconds", None)
        return values

    @model_validator(mode="after")
    def _check_condition(self) -> Self:
        if len(set(self.seeds)) != len(self.seeds) or len(set(self.drop)) != len(
            self.drop
        ):
            raise ValueError("condition seeds and dropped signals must be unique")
        if self.mask_percent == 0 and len(self.seeds) > 1:
            raise ValueError("an unmasked condition takes one seed")
        return self


class BenchmarkReasoner(TelemetryModel):
    mode: ReasoningMode
    model: NonEmptyText
    expected_digest: Digest | None = None
    max_tokens: Annotated[int, Field(strict=True, ge=512)] = 4096
    output_tokens: Annotated[int, Field(strict=True, ge=1)] = 128

    @model_validator(mode="after")
    def _check_budget(self) -> Self:
        if self.output_tokens >= self.max_tokens:
            raise ValueError("output_tokens must be less than max_tokens")
        return self


class AgentArm(TelemetryModel):
    name: Identifier
    mode: Literal["agent"]
    policy: Policy = Policy.FIXED
    priorities: tuple[ServiceSelection, ...] = ()
    preserve_metric_attributes: bool = False
    explore_services: Count | None = None
    min_score_margin: Annotated[float, Field(ge=0)] = 0.0
    log_contains: LogSubstring | None = DEFAULT_LOG_CONTAINS
    scheduler: Identifier | None = None
    reasoner: BenchmarkReasoner | None = None

    @model_validator(mode="after")
    def _check_margin(self) -> Self:
        if self.min_score_margin and self.reasoner is not None:
            raise ValueError("min_score_margin requires a deterministic agent arm")
        return self


class SnapshotArm(TelemetryModel):
    name: Identifier
    mode: Literal["snapshot"]
    detector: DetectorChoice = DetectorChoice.ROBUST
    ranker: RankerChoice = RankerChoice.ANOMALY


Arm = Annotated[AgentArm | SnapshotArm, Field(discriminator="mode")]


class BenchmarkManifest(TelemetryModel):
    schema_version: Literal["0.1", "0.2"] = "0.2"
    cases: Annotated[tuple[BenchmarkCase, ...], Field(min_length=1)]
    conditions: Annotated[tuple[ReplayCondition, ...], Field(min_length=1)]
    arms: Annotated[tuple[Arm, ...], Field(min_length=1)]
    window_seconds: Annotated[int, Field(strict=True, ge=1, le=315_360_000)] = 60
    queries: Count = 5
    timeout_seconds: Annotated[float, Field(gt=0)] = 30

    @model_validator(mode="after")
    def _check_unique(self) -> Self:
        if self.schema_version == "0.1" and any(
            isinstance(arm, AgentArm) and arm.reasoner is not None for arm in self.arms
        ):
            raise ValueError("model benchmark arms require manifest schema version 0.2")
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

    @classmethod
    def from_investigation(cls, report: InvestigationReport, *, records: int) -> Self:
        """Count the audited query outcomes and include the reader's record total."""
        counts = Counter(call.status for call in report.calls)
        return cls(
            ok=counts[Availability.OK],
            empty=counts[Availability.EMPTY],
            unavailable=counts[Availability.UNAVAILABLE],
            errors=counts["error"],
            records=records,
            late=sum(call.late for call in report.calls),
        )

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
    conclusion: ReasonedConclusion | None = None

    @model_validator(mode="after")
    def _check_report(self) -> Self:
        services = tuple(candidate.service for candidate in self.report.candidates)
        if len(set(services)) != len(services):
            raise ValueError("a prediction must rank each service at most once")
        if isinstance(self.report, InvestigationReport):
            audited_cost = type(self.cost).from_investigation(
                self.report, records=self.cost.records
            )
            if self.cost != audited_cost:
                raise ValueError("agent query cost must match the call audit")
            if not self.report.abstained and not services:
                raise ValueError("a non-abstaining agent must rank a service")
        if self.conclusion is not None:
            self._check_conclusion(self.conclusion)
        return self

    def _check_conclusion(self, conclusion: ReasonedConclusion) -> None:
        if not isinstance(self.report, InvestigationReport):
            raise ValueError("a model conclusion requires an agent report")
        usage = conclusion.prompt_tokens, conclusion.completion_tokens
        if min(usage) < 0 or self.report.model_tokens != sum(usage):
            raise ValueError("agent model token totals must match the conclusion")
        if conclusion.outcome != "supported":
            if conclusion.candidate is not None or conclusion.evidence:
                raise ValueError(
                    "an unsupported conclusion cannot name a candidate or citations"
                )
            return
        citations = {
            call.evidence
            for call in self.report.calls
            if call.service == conclusion.candidate
            and call.status is Availability.OK
            and not call.late
            and call.evidence is not None
        }
        if conclusion.mode is ReasoningMode.HYBRID:
            citations.intersection_update(
                ref
                for candidate in self.report.candidates
                if candidate.service == conclusion.candidate
                for ref in candidate.evidence
            )
        if (
            conclusion.candidate is None
            or not conclusion.evidence
            or not citations.issuperset(conclusion.evidence)
        ):
            raise ValueError(
                "model candidate must cite observed evidence for its service"
            )

    @property
    def ranking(self) -> tuple[ServiceId, ...]:
        if self.conclusion is not None:
            return (
                (self.conclusion.candidate,)
                if self.conclusion.candidate is not None
                else ()
            )
        return tuple(candidate.service for candidate in self.report.candidates)

    @property
    def abstained(self) -> bool:
        if self.conclusion is not None:
            return self.conclusion.outcome != "supported"
        if isinstance(self.report, InvestigationReport):
            return self.report.abstained
        return self.report.status == "insufficient_evidence"


class PredictionLedger(TelemetryModel):
    schema_version: Literal["0.1", "0.2"] = "0.2"
    siops_version: str
    manifest: BenchmarkManifest
    bundles: dict[Identifier, dict[str, Digest]]
    predictions: tuple[Prediction, ...]
    local_models: dict[Identifier, OllamaModelIdentity] = Field(default_factory=dict)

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
        query_budgets = {
            condition.name: condition.query_budget(self.manifest.queries)
            for condition in self.manifest.conditions
        }
        reasoners = {
            arm.name: arm.reasoner
            for arm in arms.values()
            if isinstance(arm, AgentArm) and arm.reasoner is not None
        }
        if self.schema_version == "0.1" and reasoners:
            raise ValueError(
                "model benchmark arms require prediction schema version 0.2"
            )
        if set(self.local_models) != set(reasoners):
            raise ValueError("local model identities must match the model arms")
        for name, reasoner in reasoners.items():
            identity = self.local_models[name]
            if identity.name not in {reasoner.model, f"{reasoner.model}:latest"} or (
                reasoner.expected_digest is not None
                and identity.digest != reasoner.expected_digest
            ):
                raise ValueError(f"local model identity does not match arm {name}")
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
                    or row.report.min_score_margin != arm.min_score_margin
                    or row.report.log_contains != arm.log_contains
                    or row.report.scheduler != arm.scheduler
                    or row.cost.queries > query_budgets[row.condition]
                ):
                    raise ValueError(f"invalid agent report for {key}")
                if arm.reasoner is None:
                    if row.conclusion is not None or row.report.model_tokens:
                        raise ValueError(f"unexpected model result for {key}")
                elif row.conclusion is None or row.conclusion.mode != arm.reasoner.mode:
                    raise ValueError(
                        f"missing or mismatched model conclusion for {key}"
                    )
                elif row.conclusion.outcome == "supported" and (
                    row.report.model_tokens > arm.reasoner.max_tokens
                    or row.conclusion.completion_tokens > arm.reasoner.output_tokens
                ):
                    raise ValueError(
                        f"supported model conclusion exceeds the budget for {key}"
                    )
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

    def targets_for(self, cases: Collection[str]) -> dict[str, frozenset[ServiceId]]:
        targets = {label.id: frozenset(label.services) for label in self.cases}
        if len(targets) != len(self.cases) or set(targets) != set(cases):
            raise ValueError("labels must contain exactly one entry per benchmark case")
        return targets


class BenchmarkGroup(TelemetryModel):
    id: Identifier
    group: Identifier


class BenchmarkGroups(TelemetryModel):
    """Evaluator-only assignment of incidents to independent sampling groups."""

    schema_version: Literal["0.1"] = "0.1"
    cases: Annotated[tuple[BenchmarkGroup, ...], Field(min_length=1)]


class ModelUsage(TelemetryModel):
    prompt_tokens: Count
    completion_tokens: Count
    outcomes: dict[str, Count]


class BenchmarkSummary(TelemetryModel):
    condition: Identifier
    arm: Identifier
    observations: int
    top1: float
    top3: float | None = None
    top5: float | None = None
    mrr: float
    operational_top1: float
    coverage: float
    selective_accuracy: float | None = None
    cost: QueryCost
    queries: int
    median_seconds: float
    model_usage: ModelUsage | None = None


class GroupedTop1Interval(TelemetryModel):
    lower: float
    upper: float
    groups: Count
    cases: Count
    resamples: Count
    seed: int
    leave_one_group_out_min: float
    leave_one_group_out_max: float


class PairedComparison(TelemetryModel):
    condition: Identifier
    baseline: Identifier
    challenger: Identifier
    delta_top1: float
    correct_to_incorrect: int
    incorrect_to_correct: int
    harmed_cases: tuple[Identifier, ...]
    rescued_cases: tuple[Identifier, ...]
    top1_interval_95: GroupedTop1Interval | None = None


class BenchmarkRunInfo(TelemetryModel):
    siops_version: str
    cases: Count
    window_seconds: Count
    queries: Count
    timeout_seconds: float
    conditions: tuple[ReplayCondition, ...]
    models: dict[Identifier, OllamaModelIdentity]


class BenchmarkEvaluation(TelemetryModel):
    schema_version: Literal["0.1", "0.2", "0.3"] = "0.3"
    summaries: tuple[BenchmarkSummary, ...]
    comparisons: tuple[PairedComparison, ...]
    run: BenchmarkRunInfo | None = None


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
    answered = [rank for row, rank in rows if not row.abstained]
    correct = answered.count(1)
    conclusions = [row.conclusion for row, _ in rows if row.conclusion is not None]
    return BenchmarkSummary(
        condition=condition,
        arm=arm,
        observations=len(rows),
        top1=mean(rank == 1 for _, rank in rows),
        top3=mean(0 < rank <= 3 for _, rank in rows),
        top5=mean(0 < rank <= 5 for _, rank in rows),
        mrr=mean(1 / rank if rank else 0 for _, rank in rows),
        operational_top1=correct / len(rows),
        coverage=len(answered) / len(rows),
        selective_accuracy=correct / len(answered) if answered else None,
        cost=cost,
        queries=cost.queries,
        median_seconds=median(row.elapsed_seconds for row, _ in rows),
        model_usage=(
            ModelUsage(
                prompt_tokens=sum(result.prompt_tokens for result in conclusions),
                completion_tokens=sum(
                    result.completion_tokens for result in conclusions
                ),
                outcomes=dict(Counter(result.outcome for result in conclusions)),
            )
            if conclusions
            else None
        ),
    )


def _grouped_top1_interval(
    pairing_deltas: Counter[str],
    groups: dict[str, str],
    seeds_per_case: int,
    resamples: int,
    seed: int,
) -> GroupedTop1Interval:
    cases_by_group: dict[str, list[str]] = defaultdict(list)
    for case, group in groups.items():
        cases_by_group[group].append(case)
    group_totals = [
        (sum(pairing_deltas[case] for case in cases), len(cases))
        for _, cases in sorted(cases_by_group.items())
    ]
    generator = Random(seed)
    estimates = []
    for _ in range(resamples):
        sample = generator.choices(group_totals, k=len(group_totals))
        estimates.append(
            sum(delta for delta, _ in sample)
            / (seeds_per_case * sum(cases for _, cases in sample))
        )
    bounds = quantiles(estimates, n=40, method="inclusive")
    total_delta = sum(pairing_deltas.values())
    leave_one_out = [
        (total_delta - delta) / (seeds_per_case * (len(groups) - cases))
        for delta, cases in group_totals
    ]
    return GroupedTop1Interval(
        lower=bounds[0],
        upper=bounds[-1],
        groups=len(group_totals),
        cases=len(groups),
        resamples=resamples,
        seed=seed,
        leave_one_group_out_min=min(leave_one_out),
        leave_one_group_out_max=max(leave_one_out),
    )


def score_benchmark(
    ledger: PredictionLedger,
    labels: BenchmarkLabels,
    *,
    groups: BenchmarkGroups | None = None,
    bootstrap_resamples: int = 2_000,
    bootstrap_seed: int = 0,
) -> BenchmarkEvaluation:
    """Score immutable prediction rows without replay dependencies or telemetry."""
    targets = labels.targets_for(ledger.bundles)
    group_ids = {}
    if groups is not None:
        group_ids = {case.id: case.group for case in groups.cases}
        if len(group_ids) != len(groups.cases) or set(group_ids) != set(targets):
            raise ValueError("groups must contain exactly one entry per benchmark case")
        if len(set(group_ids.values())) < 2:
            raise ValueError("bootstrap requires at least two distinct case groups")
        if bootstrap_resamples < 2:
            raise ValueError("bootstrap requires at least two resamples")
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
            pairing_deltas: Counter[str] = Counter()
            for (case_id, seed), (_, rank) in baseline.items():
                alternative = challenger[case_id, seed][1]
                delta = int(alternative == 1) - int(rank == 1)
                if delta < 0:
                    harmed.append(case_id)
                elif delta > 0:
                    rescued.append(case_id)
                pairing_deltas[case_id] += delta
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
                    top1_interval_95=(
                        _grouped_top1_interval(
                            pairing_deltas,
                            group_ids,
                            len(condition.seeds),
                            bootstrap_resamples,
                            bootstrap_seed,
                        )
                        if group_ids
                        else None
                    ),
                )
            )
    return BenchmarkEvaluation(
        summaries=tuple(summaries),
        comparisons=tuple(comparisons),
        run=BenchmarkRunInfo(
            siops_version=ledger.siops_version,
            cases=len(ledger.manifest.cases),
            window_seconds=ledger.manifest.window_seconds,
            queries=ledger.manifest.queries,
            timeout_seconds=ledger.manifest.timeout_seconds,
            conditions=ledger.manifest.conditions,
            models=ledger.local_models,
        ),
    )
