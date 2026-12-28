"""Predict and score probe-to-RCA on paired local OpenTelemetry Demo sessions."""

import argparse
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median

from re2_ob_rca import read, write

_CASES = [(session, f"case-{number}") for session in ("a", "b") for number in (1, 2, 3)]
_THRESHOLDS = (1, 2, 3)


def predict(source: Path, destination: Path) -> None:
    from siops.alerts import ProbeOutcome
    from siops.triage import triage_probes

    destination.mkdir()
    for session, case in _CASES:
        runs = destination / session / case
        runs.mkdir(parents=True)
        probes_file = source / session / case / "probes.jsonl"
        telemetry = source / session / "otlp"
        probes = [
            ProbeOutcome.model_validate_json(line)
            for line in probes_file.read_text(encoding="utf-8").splitlines()
        ]
        if not probes:
            raise ValueError(f"missing probe outcomes for {session}/{case}")
        write(
            runs / "observation.json",
            {
                "start": probes[0].observed_at.isoformat(),
                "end": probes[-1].observed_at.isoformat(),
                "statuses": dict(Counter(str(probe.status) for probe in probes)),
            },
        )
        for threshold in _THRESHOLDS:
            result = triage_probes(
                probes,
                telemetry,
                runs / str(threshold),
                failures=threshold,
                recoveries=2,
                max_gap=timedelta(seconds=10),
                window=timedelta(seconds=30),
                max_queries=5,
            )
            print(
                f"{session}/{case}, {threshold} failures: {len(result.entries)} alerts"
            )


def _date(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


def score(predictions: Path, evaluator: Path, output: Path) -> None:
    totals = {}
    for threshold in _THRESHOLDS:
        rows = []
        for session, case in _CASES:
            labeled = read(evaluator / session / case / "evaluator" / "truth.json")
            run = predictions / session / case
            observation = read(run / "observation.json")
            report = read(run / str(threshold) / "triage.json")
            if report["failures"] != threshold:
                raise ValueError("prediction does not match the frozen threshold")
            start, end = map(_date, (observation["start"], observation["end"]))
            changed, restored = map(
                _date, (labeled["changed_at"], labeled["restored_at"])
            )
            sustained = labeled["scenario"] == "sustained"
            matched = None
            false_alerts = negative_time_alerts = 0
            for entry in report["entries"]:
                detected = _date(entry["alert"]["detected_at"])
                positive_time = sustained and changed <= detected < restored
                if positive_time and matched is None:
                    matched = entry
                else:
                    false_alerts += 1
                    negative_time_alerts += not positive_time
            candidate = None
            queries = 0
            if matched and (investigation := matched["investigation"]):
                queries = len(investigation["calls"])
                if not investigation["abstained"] and investigation["candidates"]:
                    candidate = investigation["candidates"][0]["service"]["name"]
            rows.append(
                {
                    "session": session,
                    "case": case,
                    "scenario": labeled["scenario"],
                    "negative_seconds": (end - start).total_seconds()
                    - ((restored - changed).total_seconds() if sustained else 0),
                    "false_alerts": false_alerts,
                    "negative_time_alerts": negative_time_alerts,
                    "missed": sustained and matched is None,
                    "delay_seconds": (
                        _date(matched["alert"]["detected_at"]) - changed
                    ).total_seconds()
                    if matched
                    else None,
                    "matched_status": matched["status"] if matched else None,
                    "candidate": candidate,
                    "correct": sustained and candidate == labeled["culprit"],
                    "queries": queries,
                    "statuses": observation["statuses"],
                }
            )
        delays = [
            row["delay_seconds"] for row in rows if row["delay_seconds"] is not None
        ]
        hits = len(delays)
        misses = sum(row["missed"] for row in rows)
        false = sum(row["false_alerts"] for row in rows)
        negative_hours = sum(row["negative_seconds"] for row in rows) / 3600
        totals[str(threshold)] = {
            "matched": hits,
            "missed": misses,
            "false_alerts": false,
            "negative_hours": negative_hours,
            "false_alerts_per_negative_hour": sum(
                row["negative_time_alerts"] for row in rows
            )
            / negative_hours,
            "detection_f1": 2 * hits / (2 * hits + misses + false),
            "median_delay_seconds": median(delays) if delays else None,
            "correct_top_1": sum(row["correct"] for row in rows),
            "rows": rows,
        }
    write(output, totals)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    predicting = modes.add_parser("predict")
    predicting.add_argument("--source", type=Path, required=True)
    predicting.add_argument("--output", type=Path, required=True)
    scoring = modes.add_parser("score")
    scoring.add_argument("--predictions", type=Path, required=True)
    scoring.add_argument("--evaluator", type=Path, required=True)
    scoring.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.mode == "predict":
        predict(args.source, args.output)
    else:
        score(args.predictions, args.evaluator, args.output)
