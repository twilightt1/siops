"""Run the offline RE2-OB pilot and score it in a separate evaluator process."""

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, payload):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True, allow_nan=False)
        handle.write("\n")


def predict_case(bundles, case_id):
    from siops.rca import (
        AnomalyRanker,
        GraphRanker,
        IsolationForestDetector,
        RCAEngine,
        RobustDetector,
        TemporalRanker,
    )
    from siops.rca.rankers import service_key
    from siops.telemetry import TimeWindow
    from siops.telemetry.replay import ReplayReader

    reader = ReplayReader.from_bundle(bundles / case_id)
    if reader.incident.incident_id != case_id:
        raise ValueError(f"unexpected bundle ID for {case_id}")
    start, end = reader.incident.observation_start, reader.incident.observation_end
    middle = start + (end - start) / 2
    reference, incident = (
        TimeWindow(start=start, end=middle),
        TimeWindow(start=middle, end=end),
    )
    row = {"id": case_id, "methods": {}}
    for detector in (RobustDetector(), IsolationForestDetector()):
        result = RCAEngine(detector, AnomalyRanker()).investigate(
            reader, reference=reference, incident=incident
        )
        row["methods"][f"{detector.name}/anomaly"] = [
            candidate.service.name for candidate in result.candidates
        ]
        strengths = {
            candidate.service: candidate.anomaly_score
            for candidate in result.candidates
        }
        onsets = {
            candidate.service: candidate.onset
            for candidate in result.candidates
            if candidate.onset is not None
        }
        for ranker in (GraphRanker(), TemporalRanker()):
            scores = ranker.score(strengths, result.dependencies, onsets=onsets)
            row["methods"][f"{detector.name}/{ranker.name}"] = [
                service.name
                for service in sorted(
                    scores, key=lambda service: (-scores[service], service_key(service))
                )
            ]
        row["trace_edges"] = len(result.dependencies)
        row["trace_truncated"] = result.traces_truncated
        row["metrics_truncated"] = result.metrics_truncated
    return row


def predict(args):
    ids = read(args.cases)
    if (
        not ids
        or len(set(ids)) != len(ids)
        or any(not item.startswith("ob-") or not item[3:].isdigit() for item in ids)
    ):
        raise ValueError("expected a non-empty list of unique opaque RE2-OB case IDs")
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        predictions = list(pool.map(partial(predict_case, args.bundles), ids))
    write(args.output, {"cases": ids, "prediction_rows": predictions})


def evaluate(args):
    from RCAEval.benchmark.evaluation import Evaluator
    from RCAEval.benchmark.scoring import service_ranks
    from RCAEval.classes.graph import Node

    prediction = read(args.predictions)
    ids = prediction["cases"]
    rows = prediction["prediction_rows"]
    if [r["id"] for r in rows] != ids:
        raise ValueError("prediction rows do not match the frozen case order")
    labels = {row["id"]: row for row in read(args.labels)}
    methods = {name: [] for name in rows[0]["methods"]}
    methods["BARO"] = []
    for row in rows:
        truth = labels[row["id"]]
        for name, ranking in row["methods"].items():
            methods[name].append((row["id"], truth["service"], ranking))
        raw_case = truth["source"].removeprefix("re2ob_")
        methods["BARO"].append(
            (row["id"], truth["service"], read(args.baro / f"{raw_case}.json")["0"])
        )

    summary = {}
    for name, predictions in methods.items():
        evaluator = Evaluator()
        placements = []
        for case_id, service, prediction_rank in predictions:
            ranked = service_ranks(prediction_rank)
            evaluator.add_case(ranked, Node(service, "unknown"))
            rank = next(
                (i for i, item in enumerate(ranked, 1) if item.entity == service), None
            )
            placements.append(
                {"id": case_id, "rank": rank, "emitted_ranking": bool(ranked)}
            )
        summary[name] = {
            "top_1": evaluator.accuracy_service(1),
            "top_3": evaluator.accuracy_service(3),
            "avg_at_5": evaluator.average_service(5),
            "mrr": sum(1 / item["rank"] for item in placements if item["rank"])
            / len(placements),
            "ranked_cases": sum(item["emitted_ranking"] for item in placements),
            "placements": placements,
        }
    write(
        args.output,
        {
            "cases": ids,
            "methods": summary,
            "trace_truncated_cases": sum(r["trace_truncated"] for r in rows),
            "metrics_truncated_cases": sum(r["metrics_truncated"] for r in rows),
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    run = modes.add_parser("predict")
    for name in ("bundles", "cases", "output"):
        run.add_argument(f"--{name}", required=True, type=Path)
    run.add_argument("--jobs", type=int, default=2)
    run.set_defaults(action=predict)
    score = modes.add_parser("score")
    for name in ("predictions", "labels", "baro", "output"):
        score.add_argument(f"--{name}", required=True, type=Path)
    score.set_defaults(action=evaluate)
    args = parser.parse_args()
    args.action(args)


if __name__ == "__main__":
    main()
