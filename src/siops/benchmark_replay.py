"""Run benchmark predictions on public Incident Bundles."""

from collections import Counter
from datetime import timedelta
from hashlib import file_digest
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from siops.agent.evidence import EvidenceStore
from siops.agent.investigation import InvestigationReport, Investigator
from siops.agent.priorities import resolve_priorities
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


def _investigate(
    arm: Arm,
    manifest: BenchmarkManifest,
    metadata: Incident,
    reader: _CountedReader,
    reference: TimeWindow,
    incident: TimeWindow,
    evidence: Path,
) -> InvestigationReport | Investigation:
    if isinstance(arm, AgentArm):
        inventory = reader.get_services().records
        priorities = resolve_priorities(arm.priorities, inventory)
        tools = InvestigationTools(
            reader,
            metadata,
            inventory,
            EvidenceStore(evidence),
            max_queries=manifest.queries,
            timeout_seconds=manifest.timeout_seconds,
            as_of=incident.end,
        )
        return Investigator(
            arm.policy, preserve_metric_attributes=arm.preserve_metric_attributes
        ).run(
            tools,
            inventory,
            reference=reference,
            incident=incident,
            priorities=priorities,
        )
    return make_engine(arm.detector, arm.ranker).investigate(
        reader, reference=reference, incident=incident
    )


def predict_benchmark(
    manifest: BenchmarkManifest, bundles: Path, output: Path
) -> PredictionLedger:
    """Write a complete ledger and agent evidence to a new output directory."""
    bundles = bundles.resolve(strict=True)
    output = output.parent.resolve(strict=True) / output.name
    if output.is_relative_to(bundles):
        raise ValueError("prediction output must be outside the bundle root")
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)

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
                for seed in condition.seeds:
                    replay = source
                    if condition.mask_percent:
                        replay = replay.with_missing_telemetry(
                            seed=seed, percent=condition.mask_percent
                        )
                    if condition.drop:
                        replay = replay.with_dropped_signals(condition.drop)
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
                        started = monotonic()
                        report = _investigate(
                            arm,
                            manifest,
                            metadata,
                            reader,
                            reference,
                            incident,
                            evidence,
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
                            )
                        )
            if _fingerprints(bundle, metadata) != fingerprints[case.id]:
                raise ValueError(f"bundle changed during prediction for {case.id}")
        ledger = PredictionLedger(
            siops_version=version("siops"),
            manifest=manifest,
            bundles=fingerprints,
            predictions=tuple(rows),
        )
        (staging / "predictions.json").write_text(
            ledger.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
        if output.exists() or output.is_symlink():
            raise FileExistsError(output)
        staging.rename(output)
    return ledger
