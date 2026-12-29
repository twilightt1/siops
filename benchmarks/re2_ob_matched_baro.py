"""Compare the pinned RCAEval BARO ranker with SIOps on the same RE2-OB metrics."""

import argparse
import platform
import subprocess
import sys
from dataclasses import dataclass
from datetime import timedelta
from hashlib import file_digest
from importlib.metadata import version
from pathlib import Path

from re2_ob_rca import read, write

from siops.rca import AnomalyRanker, RCAEngine, RobustDetector, TemporalRanker
from siops.telemetry import (
    Availability,
    LogQuery,
    LogRecord,
    MetricPoint,
    MetricQuery,
    QueryResult,
    ServiceId,
    Signal,
    TimeWindow,
    TraceQuery,
    TraceSpan,
)
from siops.telemetry.replay import ReplayReader

_RCAEVAL = "3c3e25f3f50a511beb777117b63ead4acb8fdf5a"
_CASES = Path(__file__).with_name("re2_ob_test_ids.json")
_WINDOW_SECONDS = 60
_LIMIT = 12_000


@dataclass(frozen=True)
class _MatchedMetricReader:
    source: ReplayReader
    slices: dict[MetricQuery, QueryResult[MetricPoint]]

    def get_services(self) -> QueryResult[ServiceId]:
        return self.source.get_services()

    def query_metrics(self, request: MetricQuery) -> QueryResult[MetricPoint]:
        return self.slices[request]

    def search_logs(self, request: LogQuery) -> QueryResult[LogRecord]:
        return self.source.search_logs(request)

    def get_traces(self, request: TraceQuery) -> QueryResult[TraceSpan]:
        return self.source.get_traces(request)


def predict_case(bundles: Path, case_id: str) -> dict[str, object]:
    import pandas as pd
    from RCAEval.e2e.baro import baro

    bundle = bundles / case_id
    reader = ReplayReader.from_bundle(bundle).with_dropped_signals(
        (Signal.LOGS, Signal.TRACES)
    )
    if reader.incident.incident_id != case_id:
        raise ValueError(f"unexpected bundle ID for {case_id}")
    start = reader.incident.observation_start
    end = reader.incident.observation_end
    pivot = start + (end - start) / 2
    width = timedelta(seconds=_WINDOW_SECONDS)
    reference = TimeWindow(start=max(start, pivot - width), end=pivot)
    incident = TimeWindow(start=pivot, end=min(end, pivot + width))
    queries = {
        MetricQuery(service=service, window=window, limit=_LIMIT): reader.query_metrics(
            MetricQuery(service=service, window=window, limit=_LIMIT)
        )
        for service in reader.get_services().records
        for window in (reference, incident)
    }
    if any(result.truncated for result in queries.values()):
        raise ValueError(f"truncated metric input for {case_id}")
    records = [point for result in queries.values() for point in result.records]
    if any(point.unit is not None or point.attributes for point in records):
        raise ValueError(f"expected plain RE2-OB metric series for {case_id}")
    wide = pd.DataFrame(
        (
            (
                point.timestamp.timestamp(),
                f"{point.service.name}_{point.name}",
                point.value,
            )
            for point in records
        ),
        columns=["time", "series", "value"],
    ).pivot(index="time", columns="series", values="value")
    # BARO consumes a wide matrix. Keep only timestamps complete across the
    # metric inventory and give exactly the same rows to the SIOps detector.
    aligned = wide.dropna()
    boundary = pivot.timestamp()
    if aligned.empty or not aligned.index.min() < boundary <= aligned.index.max():
        raise ValueError(
            f"expected aligned reference and incident metrics for {case_id}"
        )
    timestamps = set(aligned.index)
    slices = {}
    for request, result in queries.items():
        if result.status is not Availability.OK:
            slices[request] = result
            continue
        points = tuple(
            point
            for point in result.records
            if point.timestamp.timestamp() in timestamps
        )
        slices[request] = QueryResult(
            status=Availability.OK if points else Availability.EMPTY,
            source=result.source,
            records=points,
        )
    matched = _MatchedMetricReader(reader, slices)
    methods = {
        "BARO": baro(aligned.reset_index(), inject_time=boundary, dataset="re2-ob")[
            "ranks"
        ]
    }
    for ranker in (AnomalyRanker(), TemporalRanker()):
        report = RCAEngine(RobustDetector(), ranker).investigate(
            matched, reference=reference, incident=incident, metric_limit=_LIMIT
        )
        methods[ranker.name] = [item.service.name for item in report.candidates]
    fingerprints = {}
    for name in ("manifest.json", "services.parquet", "metrics.parquet"):
        with (bundle / name).open("rb") as stream:
            fingerprints[name] = file_digest(stream, "sha256").hexdigest()
    return {
        "id": case_id,
        "method_rankings": methods,
        "reference": reference.model_dump(mode="json"),
        "incident": incident.model_dump(mode="json"),
        "metric_queries": len(queries),
        "metric_records": sum(len(result.records) for result in slices.values()),
        "dropped_timestamps": len(wide) - len(aligned),
        "fingerprints": fingerprints,
    }


def score(predictions: Path, labels: Path) -> dict[str, object]:
    from RCAEval.benchmark.evaluation import Evaluator
    from RCAEval.benchmark.scoring import service_ranks
    from RCAEval.classes.graph import Node

    evidence = read(predictions)
    rows = evidence["results"]
    if evidence["rcaeval_revision"] != _RCAEVAL or [row["id"] for row in rows] != read(
        _CASES
    ):
        raise ValueError("predictions do not match the frozen benchmark")
    truth = {
        row["id"]: row["service"] for row in read(labels) if row["split"] == "test"
    }
    if set(truth) != {row["id"] for row in rows}:
        raise ValueError("evaluator labels do not match the frozen benchmark")
    scores = {}
    for method in ("BARO", "anomaly", "temporal"):
        evaluator = Evaluator()
        placements = {}
        for row in rows:
            case_id = row["id"]
            service = truth[case_id]
            ranking = service_ranks(row["method_rankings"][method])
            evaluator.add_case(ranking, Node(service, "unknown"))
            placements[case_id] = next(
                (
                    position
                    for position, node in enumerate(ranking, 1)
                    if node.entity == service
                ),
                None,
            )
        scores[method] = {
            "ac_at_1": evaluator.accuracy_service(1),
            "ac_at_3": evaluator.accuracy_service(3),
            "ac_at_5": evaluator.accuracy_service(5),
            "mrr": sum(1 / rank for rank in placements.values() if rank) / len(rows),
            "case_ranks": placements,
        }
    return {"cases": len(rows), "methods": scores}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--rcaeval", required=True, type=Path, help="Pinned RCAEval checkout."
    )
    modes = parser.add_subparsers(dest="mode", required=True)
    predictor = modes.add_parser("predict")
    predictor.add_argument("bundles", type=Path)
    predictor.add_argument("output", type=Path)
    evaluator = modes.add_parser("score")
    evaluator.add_argument("predictions", type=Path)
    evaluator.add_argument("labels", type=Path)
    evaluator.add_argument("output", type=Path)
    options = parser.parse_args()

    checkout = options.rcaeval.resolve(strict=True)
    revision = subprocess.check_output(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True
    ).strip()
    if revision != _RCAEVAL or subprocess.check_output(
        ["git", "-C", str(checkout), "status", "--porcelain", "--untracked-files=no"],
        text=True,
    ):
        raise ValueError(f"expected a clean checkout of RCAEval {_RCAEVAL}")
    sys.path.insert(0, str(checkout))
    if options.mode == "predict":
        write(
            options.output,
            {
                "rcaeval_revision": revision,
                "window_seconds": _WINDOW_SECONDS,
                "metric_record_limit": _LIMIT,
                "environment": {"python": platform.python_version()}
                | {
                    name: version(name)
                    for name in ("siops", "duckdb", "pandas", "numpy", "scikit-learn")
                },
                "results": [
                    predict_case(options.bundles, case_id) for case_id in read(_CASES)
                ],
            },
        )
    else:
        write(options.output, score(options.predictions, options.labels))


if __name__ == "__main__":
    main()
