"""Predict and score probe-to-RCA on paired local OpenTelemetry Demo sessions."""

import argparse
import json
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median

from re2_ob_rca import read, write

_COUNTS = {"cart": 3, "crossover": 7}
_THRESHOLDS = (1, 2, 3)


def cases(profile: str):
    return (
        (session, f"case-{number}")
        for session in ("a", "b")
        for number in range(1, _COUNTS[profile] + 1)
    )


def predict(
    source: Path, destination: Path, profile: str, *, bundle_input: bool = False
) -> None:
    from siops.alerts import ProbeOutcome
    from siops.triage import triage_probes

    destination.mkdir()
    for session, case in cases(profile):
        runs = destination / session / case
        runs.mkdir(parents=True)
        episode = source / session / case
        probes_file = episode / "probes.jsonl"
        telemetry = episode / "telemetry" if bundle_input else source / session / "otlp"
        probes = [
            ProbeOutcome.model_validate_json(line)
            for line in probes_file.read_text(encoding="utf-8").splitlines()
        ]
        by_monitor = {}
        for probe in probes:
            by_monitor.setdefault(probe.service.name, []).append(probe)
        if len(by_monitor) != (2 if profile == "crossover" else 1):
            raise ValueError(f"unexpected probe inventory for {session}/{case}")
        write(
            runs / "observation.json",
            {
                "start": probes[0].observed_at.isoformat(),
                "end": probes[-1].observed_at.isoformat(),
                "statuses": dict(Counter(str(probe.status) for probe in probes)),
                "monitors": {
                    name: {
                        "start": samples[0].observed_at.isoformat(),
                        "end": samples[-1].observed_at.isoformat(),
                        "statuses": dict(
                            Counter(str(probe.status) for probe in samples)
                        ),
                    }
                    for name, samples in by_monitor.items()
                },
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
                bundle_input=bundle_input,
            )
            print(
                f"{session}/{case}, {threshold} failures: {len(result.entries)} alerts"
            )


def _date(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


def score(predictions: Path, evaluator: Path, output: Path, profile: str) -> None:
    totals = {}
    for threshold in _THRESHOLDS:
        rows = []
        for session, case in cases(profile):
            labeled = read(evaluator / session / case / "evaluator" / "truth.json")
            run = predictions / session / case
            observation = read(run / "observation.json")
            report = read(run / str(threshold) / "triage.json")
            if report["failures"] != threshold:
                raise ValueError("prediction does not match the frozen threshold")
            changed, restored = map(
                _date, (labeled["changed_at"], labeled["restored_at"])
            )
            affected_monitor = labeled.get("monitor", "storefront")
            monitors = observation.get("monitors", {affected_monitor: observation})
            if affected_monitor not in monitors:
                raise ValueError(f"missing the labeled monitor for {session}/{case}")
            exposure = 0.0
            for monitor in monitors.values():
                start, end = map(_date, (monitor["start"], monitor["end"]))
                if not start <= changed < restored <= end:
                    raise ValueError(f"incomplete probe exposure for {session}/{case}")
                exposure += (end - start).total_seconds()
            sustained = labeled["scenario"] == "sustained"
            matched = None
            false_alerts = negative_time_alerts = 0
            for entry in report["entries"]:
                detected = _date(entry["alert"]["detected_at"])
                positive_time = (
                    sustained
                    and entry["alert"]["service"]["name"] == affected_monitor
                    and changed <= detected < restored
                )
                if positive_time and matched is None:
                    matched = entry
                else:
                    false_alerts += 1
                    negative_time_alerts += not positive_time
            candidate = None
            rank = None
            queries = 0
            culprit_queries = []
            if matched and (investigation := matched["investigation"]):
                queries = len(investigation["calls"])
                culprit_queries = [
                    {"signal": call["signal"], "status": call["status"]}
                    for call in investigation["calls"]
                    if call["service"]["name"] == labeled["culprit"]
                ]
                if not investigation["abstained"] and investigation["candidates"]:
                    candidate = investigation["candidates"][0]["service"]["name"]
                    rank = next(
                        (
                            position
                            for position, item in enumerate(
                                investigation["candidates"], 1
                            )
                            if item["service"]["name"] == labeled["culprit"]
                        ),
                        None,
                    )
            rows.append(
                {
                    "session": session,
                    "case": case,
                    "scenario": labeled["scenario"],
                    "culprit": labeled["culprit"],
                    "monitor": affected_monitor,
                    "negative_seconds": exposure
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
                    "incident_id": matched["incident_id"] if matched else None,
                    "candidate": candidate,
                    "rank": rank,
                    "correct": sustained and candidate == labeled["culprit"],
                    "queries": queries,
                    "culprit_queries": culprit_queries,
                    "statuses": observation["statuses"],
                    "monitor_statuses": {
                        name: monitor["statuses"] for name, monitor in monitors.items()
                    },
                }
            )
        delays = [
            row["delay_seconds"] for row in rows if row["delay_seconds"] is not None
        ]
        hits = len(delays)
        misses = sum(row["missed"] for row in rows)
        false = sum(row["false_alerts"] for row in rows)
        negative_hours = sum(row["negative_seconds"] for row in rows) / 3600
        positives = [row for row in rows if row["scenario"] == "sustained"]
        target_results = {}
        for target in sorted({row["culprit"] for row in positives}):
            group = [row for row in positives if row["culprit"] == target]
            target_results[target] = {
                "incidents": len(group),
                "detected": sum(not row["missed"] for row in group),
                "top_1": sum(row["correct"] for row in group),
                "mrr": sum(1 / row["rank"] for row in group if row["rank"])
                / len(group),
            }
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
            "mrr": sum(1 / row["rank"] for row in positives if row["rank"])
            / len(positives),
            "by_culprit": target_results,
            "rows": rows,
        }
    write(output, totals)


def audit(predictions: Path, results: Path, output: Path, failures: int) -> None:
    from dataclasses import asdict

    from siops.agent.evidence import EvidenceRef, EvidenceStore
    from siops.rca.detectors import RobustDetector
    from siops.telemetry import MetricPoint, QueryResult, TimeWindow, TraceQuery
    from siops.telemetry.replay import ReplayReader

    scored = read(results)[str(failures)]["rows"]
    diagnoses = []
    for condition in scored:
        incident_id = condition["incident_id"]
        if condition["matched_status"] != "investigated" or incident_id is None:
            continue
        run = predictions / condition["session"] / condition["case"] / str(failures)
        entry = next(
            item
            for item in read(run / "triage.json")["entries"]
            if item["incident_id"] == incident_id
        )
        pivot = _date(entry["alert"]["detected_at"])
        start, end = map(_date, (entry["window"]["start"], entry["window"]["end"]))
        case_path = run / incident_id
        evidence = EvidenceStore(case_path / "evidence")
        shifts = {}
        overlapping_series = {}
        for call in entry["investigation"]["calls"]:
            if call["signal"] != "metrics" or call["evidence"] is None or call["late"]:
                continue
            ref = EvidenceRef(call["evidence"]["artifact_id"])
            artifact = evidence.load(ref)
            batch = QueryResult[MetricPoint].model_validate(artifact["response"])
            if batch.truncated:
                continue
            service = call["service"]["name"]
            dimensions = {}
            for point in batch.records:
                key = (point.name, point.unit, point.timestamp)
                dimensions.setdefault(key, set()).add(
                    json.dumps(point.attributes, sort_keys=True, separators=(",", ":"))
                )
            repeated_names = Counter(
                name
                for (name, _, _), attributes in dimensions.items()
                if len(attributes) > 1
            )
            overlapping_series[service] = repeated_names.most_common(5)
            anomaly = RobustDetector().score(
                [point for point in batch.records if point.timestamp < pivot],
                [point for point in batch.records if point.timestamp >= pivot],
            )
            if anomaly is not None:
                shifts[service] = [
                    {
                        **asdict(shift),
                        "onset": shift.onset.isoformat() if shift.onset else None,
                    }
                    for shift in anomaly.shifts[:3]
                ]
        trace_counts = {}
        replay = ReplayReader.from_bundle(case_path / "bundle")
        for phase, window in (
            ("reference", TimeWindow(start=start, end=pivot)),
            ("incident", TimeWindow(start=pivot, end=end)),
        ):
            trace_result = replay.get_traces(TraceQuery(window=window, limit=20_000))
            total = Counter(span.service.name for span in trace_result.records)
            flagged = Counter(
                span.service.name
                for span in trace_result.records
                if span.attributes.get("otel.status_code") == "ERROR"
            )
            trace_counts[phase] = {
                "truncated": trace_result.truncated,
                "services": {
                    service: {"spans": count, "error_spans": flagged[service]}
                    for service, count in sorted(total.items())
                },
            }
        diagnoses.append(
            {
                **condition,
                "top_metric_shifts": shifts,
                "overlapping_metric_series": overlapping_series,
                "out_of_budget_trace_audit": trace_counts,
            }
        )
    write(output, diagnoses)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    predicting = modes.add_parser("predict")
    predicting.add_argument("--source", type=Path, required=True)
    predicting.add_argument("--output", type=Path, required=True)
    predicting.add_argument("--profile", default="cart", choices=_COUNTS)
    predicting.add_argument("--bundle-input", action="store_true")
    scoring = modes.add_parser("score")
    scoring.add_argument("--predictions", type=Path, required=True)
    scoring.add_argument("--evaluator", type=Path, required=True)
    scoring.add_argument("--output", type=Path, required=True)
    scoring.add_argument("--profile", default="cart", choices=_COUNTS)
    auditing = modes.add_parser("audit")
    auditing.add_argument("--predictions", type=Path, required=True)
    auditing.add_argument("--results", type=Path, required=True)
    auditing.add_argument("--output", type=Path, required=True)
    auditing.add_argument("--failures", type=int, default=2, choices=_THRESHOLDS)
    args = parser.parse_args()
    if args.mode == "predict":
        predict(args.source, args.output, args.profile, bundle_input=args.bundle_input)
    elif args.mode == "score":
        score(args.predictions, args.evaluator, args.output, args.profile)
    else:
        audit(args.predictions, args.results, args.output, args.failures)
