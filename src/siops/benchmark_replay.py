"""Run benchmark predictions on public Incident Bundles."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from datetime import timedelta
from hashlib import file_digest
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import TYPE_CHECKING

from siops.agent.evidence import EvidenceStore
from siops.agent.investigation import InvestigationReport, Investigator
from siops.agent.priorities import resolve_priorities
from siops.agent.reasoning import (
    OllamaModelIdentity,
    OllamaReasoner,
    ReasonedConclusion,
)
from siops.agent.scheduling import QueryScheduler
from siops.agent.tools import InvestigationTools
from siops.benchmark import (
    AgentArm,
    Arm,
    BenchmarkCase,
    BenchmarkManifest,
    Prediction,
    PredictionLedger,
    QueryCost,
)
from siops.rca.engine import Investigation, make_engine
from siops.telemetry import (
    Availability,
    Incident,
    LogQuery,
    LogRecord,
    MetricPoint,
    MetricQuery,
    ServiceId,
    TimeWindow,
    TraceQuery,
    TraceSpan,
)
from siops.telemetry.reader import QueryResult, Record
from siops.telemetry.replay import ReplayReader

if TYPE_CHECKING:
    from siops.agent.workflow import InvestigationWorkflow


class _CountedReader:
    """Record telemetry read costs, excluding the shared inventory lookup."""

    def __init__(self, replay: ReplayReader, inventory: QueryResult[ServiceId]) -> None:
        self._replay = replay
        self._inventory = inventory
        self._counts: Counter[Availability] = Counter()
        self._records = 0

    def _count(self, result: QueryResult[Record]) -> QueryResult[Record]:
        self._counts[result.status] += 1
        self._records += len(result.records)
        return result

    def get_services(self) -> QueryResult[ServiceId]:
        return self._inventory

    def query_metrics(self, request: MetricQuery) -> QueryResult[MetricPoint]:
        return self._count(self._replay.query_metrics(request))

    def search_logs(self, request: LogQuery) -> QueryResult[LogRecord]:
        return self._count(self._replay.search_logs(request))

    def get_traces(self, request: TraceQuery) -> QueryResult[TraceSpan]:
        return self._count(self._replay.get_traces(request))

    def cost(self, report: InvestigationReport | Investigation) -> QueryCost:
        if isinstance(report, InvestigationReport):
            counts = Counter(call.status for call in report.calls)
            return QueryCost(
                ok=counts[Availability.OK],
                empty=counts[Availability.EMPTY],
                unavailable=counts[Availability.UNAVAILABLE],
                errors=counts["error"],
                late=sum(call.late for call in report.calls),
                records=self._records,
            )
        return QueryCost(
            ok=self._counts[Availability.OK],
            empty=self._counts[Availability.EMPTY],
            unavailable=self._counts[Availability.UNAVAILABLE],
            records=self._records,
        )


def _windows(
    metadata: Incident, case: BenchmarkCase, seconds: int
) -> tuple[TimeWindow, TimeWindow]:
    start, end = metadata.observation_start, metadata.observation_end
    pivot = case.incident_at or start + (end - start) / 2
    reference_end = case.reference_end or pivot
    if not start < reference_end <= pivot < end:
        raise ValueError(f"invalid reference or incident boundary for {case.id}")
    width = timedelta(seconds=seconds)
    return (
        TimeWindow(
            start=reference_end - min(reference_end - start, width), end=reference_end
        ),
        TimeWindow(start=pivot, end=pivot + min(end - pivot, width)),
    )


def _fingerprints(bundle: Path, incident: Incident) -> dict[str, str]:
    hashes = {}
    filenames = (
        "manifest.json",
        "services.parquet",
        *(f"{signal.value}.parquet" for signal in incident.available_signals),
    )
    for filename in filenames:
        path = bundle / filename
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"expected a local bundle file: {path}")
        with path.open("rb") as handle:
            hashes[filename] = file_digest(handle, "sha256").hexdigest()
    return hashes


def _model_workflows(
    manifest: BenchmarkManifest, port: int
) -> tuple[dict[str, InvestigationWorkflow], dict[str, OllamaModelIdentity]]:
    workflows: dict[str, InvestigationWorkflow] = {}
    identities = {}
    for arm in manifest.arms:
        if not isinstance(arm, AgentArm) or arm.reasoner is None:
            continue
        from siops.agent.workflow import InvestigationWorkflow

        config = arm.reasoner
        client = OllamaReasoner(
            config.model, port=port, expected_digest=config.expected_digest
        )
        identity = client.identify(timeout=manifest.timeout_seconds)
        identities[arm.name] = identity
        workflows[arm.name] = InvestigationWorkflow(
            OllamaReasoner(identity.name, port=port, expected_digest=identity.digest),
            mode=config.mode,
            policy=arm.policy,
            preserve_metric_attributes=arm.preserve_metric_attributes,
            explore_services=arm.explore_services,
            log_contains=arm.log_contains,
            max_tokens=config.max_tokens,
            output_tokens=config.output_tokens,
        )
    return workflows, identities


def _investigate(
    arm: Arm,
    metadata: Incident,
    reader: _CountedReader,
    reference: TimeWindow,
    incident: TimeWindow,
    evidence: Path,
    workflow: InvestigationWorkflow | None,
    scheduler: QueryScheduler | None,
    *,
    max_queries: int,
    timeout_seconds: float,
) -> tuple[InvestigationReport | Investigation, ReasonedConclusion | None]:
    if isinstance(arm, AgentArm):
        inventory = reader.get_services().records
        priorities = resolve_priorities(arm.priorities, inventory)
        store = EvidenceStore(evidence)
        tools = InvestigationTools(
            reader,
            metadata,
            inventory,
            store,
            max_queries=max_queries,
            timeout_seconds=timeout_seconds,
            as_of=incident.end,
        )
        if workflow is not None:
            result = workflow.run(
                tools,
                store,
                inventory,
                reference=reference,
                incident=incident,
                priorities=priorities,
                scheduler=scheduler,
            )
            return result.investigation, result.conclusion
        report = Investigator(
            arm.policy,
            preserve_metric_attributes=arm.preserve_metric_attributes,
            explore_services=arm.explore_services,
            min_score_margin=arm.min_score_margin,
            log_contains=arm.log_contains,
            scheduler=scheduler,
        ).run(
            tools,
            inventory,
            reference=reference,
            incident=incident,
            priorities=priorities,
        )
        return report, None
    report_snapshot = make_engine(arm.detector, arm.ranker).investigate(
        reader, reference=reference, incident=incident
    )
    return report_snapshot, None


def predict_benchmark(
    manifest: BenchmarkManifest,
    bundles: Path,
    output: Path,
    *,
    ollama_port: int = 11434,
    schedulers: Mapping[str, Callable[[], QueryScheduler]] | None = None,
) -> PredictionLedger:
    """Write a complete ledger and agent evidence to a new output directory."""
    bundles = bundles.resolve(strict=True)
    output = output.parent.resolve(strict=True) / output.name
    if output.is_relative_to(bundles):
        raise ValueError("prediction output must be outside the bundle root")
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)

    factories = dict(schedulers) if schedulers is not None else {}
    required = {
        arm.scheduler
        for arm in manifest.arms
        if isinstance(arm, AgentArm) and arm.scheduler is not None
    }
    if missing := required - factories.keys():
        raise ValueError(f"unregistered query scheduler: {', '.join(sorted(missing))}")

    workflows, identities = _model_workflows(manifest, ollama_port)
    with TemporaryDirectory(prefix=".benchmark-", dir=output.parent) as temporary:
        staging = Path(temporary) / "run"
        staging.mkdir()
        fingerprints = {}
        rows = []
        for case in manifest.cases:
            bundle = bundles / case.id
            if bundle.is_symlink():
                raise ValueError(f"expected a local bundle directory for {case.id}")
            metadata = ReplayReader.from_bundle(bundle).incident
            if metadata.incident_id != case.id:
                raise ValueError(f"bundle ID does not match {case.id}")
            fingerprints[case.id] = _fingerprints(bundle, metadata)
            reference, incident = _windows(metadata, case, manifest.window_seconds)
            source = ReplayReader(bundle, metadata, as_of=incident.end)
            inventory = source.get_services()
            if inventory.status is Availability.UNAVAILABLE:
                raise ValueError(f"service inventory is unavailable for {case.id}")
            for condition in manifest.conditions:
                query_budget = condition.query_budget(manifest.queries)
                conditioned = (
                    source.with_delayed_telemetry(condition.delay_seconds)
                    if condition.delay_seconds
                    else source
                )
                if condition.drop:
                    conditioned = conditioned.with_dropped_signals(condition.drop)
                for seed in condition.seeds:
                    replay = conditioned
                    if condition.mask_percent:
                        replay = replay.with_missing_telemetry(
                            seed=seed,
                            percent=condition.mask_percent,
                            mode=condition.mask_mode,
                        )
                    for arm in manifest.arms:
                        reader = _CountedReader(replay, inventory)
                        evidence = (
                            staging
                            / "evidence"
                            / case.id
                            / condition.name
                            / str(seed)
                            / arm.name
                        )
                        scheduler = None
                        if isinstance(arm, AgentArm) and arm.scheduler is not None:
                            scheduler = factories[arm.scheduler]()
                            if scheduler.name != arm.scheduler:
                                raise ValueError(
                                    f"query scheduler name does not match arm {arm.name}"
                                )
                        started = monotonic()
                        report, conclusion = _investigate(
                            arm,
                            metadata,
                            reader,
                            reference,
                            incident,
                            evidence,
                            workflows.get(arm.name),
                            scheduler,
                            max_queries=query_budget,
                            timeout_seconds=manifest.timeout_seconds,
                        )
                        rows.append(
                            Prediction(
                                case_id=case.id,
                                condition=condition.name,
                                seed=seed,
                                arm=arm.name,
                                elapsed_seconds=monotonic() - started,
                                cost=reader.cost(report),
                                report=report,
                                conclusion=conclusion,
                            )
                        )
            if _fingerprints(bundle, metadata) != fingerprints[case.id]:
                raise ValueError(f"bundle changed during prediction for {case.id}")
        ledger = PredictionLedger(
            siops_version=version("siops"),
            manifest=manifest,
            bundles=fingerprints,
            predictions=tuple(rows),
            local_models=identities,
        )
        (staging / "predictions.json").write_text(
            ledger.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
        if output.exists() or output.is_symlink():
            raise FileExistsError(output)
        staging.rename(output)
    return ledger
