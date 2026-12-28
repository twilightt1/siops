"""Compare five-query policies with pre-recorded, label-free incident bundles."""

import argparse
from datetime import datetime
from pathlib import Path

from otel_demo_e2e import cases
from re2_ob_rca import read, write

_PROFILES = {
    "factorial": {
        "raw_fixed": (False, "fixed"),
        "attributes_fixed": (True, "fixed"),
        "raw_trace": (False, "trace-challenger"),
        "attributes_trace": (True, "trace-challenger"),
    },
    "availability": {
        "raw_fixed": (False, "fixed"),
        "raw_trace": (False, "trace-challenger"),
        "trace_fallback": (False, "trace-fallback"),
    },
}
_DETECTION_FAILURES = 2
_QUERIES = 5


def predict(
    source: Path, destination: Path, mask_seed: int | None, profile: str
) -> None:
    from siops.agent.evidence import EvidenceStore
    from siops.agent.investigation import Investigator, Policy
    from siops.agent.tools import InvestigationTools
    from siops.telemetry import TimeWindow
    from siops.telemetry.replay import ReplayReader
    from siops.triage import TriageRun

    destination.mkdir()
    rows = []
    for index, (session, case) in enumerate(cases("crossover"), 1):
        recorded = source / session / case / str(_DETECTION_FAILURES)
        triage = TriageRun.model_validate_json((recorded / "triage.json").read_bytes())
        if triage.failures != _DETECTION_FAILURES or triage.window_seconds != 30:
            raise ValueError("expected the fixed detector and 30-second windows")
        runs = []
        for entry in triage.entries:
            reports = {}
            if entry.status == "investigated":
                bundle = ReplayReader.from_bundle(
                    recorded / entry.incident_id / "bundle"
                )
                if (
                    bundle.incident.incident_id != entry.incident_id
                    or bundle.incident.observation_start != entry.window.start
                    or bundle.incident.observation_end != entry.window.end
                ):
                    raise ValueError(
                        "incident bundle does not match the recorded window"
                    )
                if mask_seed is not None:
                    bundle = bundle.with_missing_telemetry(seed=100 * mask_seed + index)
                inventory = bundle.get_services().records
                pivot = entry.alert.detected_at
                cutoff = TimeWindow(start=pivot, end=entry.window.end)
                reference = TimeWindow(start=entry.window.start, end=pivot)
                for name, (attributes, policy) in _PROFILES[profile].items():
                    evidence = EvidenceStore(
                        destination / session / case / entry.incident_id / name
                    )
                    tools = InvestigationTools(
                        bundle,
                        bundle.incident,
                        inventory,
                        evidence,
                        as_of=cutoff.end,
                        max_queries=_QUERIES,
                        timeout_seconds=30,
                    )
                    report = Investigator(
                        Policy(policy),
                        preserve_metric_attributes=attributes,
                    ).run(tools, inventory, reference=reference, incident=cutoff)
                    reports[name] = report.model_dump(mode="json")
                call_comparison = {
                    name: [
                        (call["service"], call["signal"], call["evidence"])
                        for call in report["calls"]
                    ]
                    for name, report in reports.items()
                }
                fixed = call_comparison["raw_fixed"]
                trace = call_comparison["raw_trace"]
                if any(len(calls) > _QUERIES for calls in call_comparison.values()):
                    raise ValueError("factorial exceeded the shared query budget")
                if profile == "factorial" and (
                    fixed != call_comparison["attributes_fixed"]
                    or trace != call_comparison["attributes_trace"]
                ):
                    raise ValueError(
                        "attribute grouping unexpectedly changed acquisition"
                    )
                if any(calls[:4] != fixed[:4] for calls in call_comparison.values()):
                    raise ValueError("initial metrics did not match across schedules")
            runs.append(
                {
                    "id": entry.incident_id,
                    "alert": entry.alert.model_dump(mode="json"),
                    "status": entry.status,
                    "methods": reports,
                }
            )
        rows.append({"session": session, "case": case, "alerts": runs})
        print(f"{session}/{case}: {len(runs)} alerts", flush=True)
    write(
        destination / "predictions.json",
        {"profile": profile, "mask_seed": mask_seed, "rows": rows},
    )


def _rank(report, service: str) -> int | None:
    if report is None or report["abstained"]:
        return None
    return next(
        (
            position
            for position, value in enumerate(report["candidates"], 1)
            if value["service"]["name"] == service
        ),
        None,
    )


def score(predictions: list[Path], evaluator: Path, output: Path, profile: str) -> None:
    methods = _PROFILES[profile]
    rows = []
    streams = []
    seeds = set()
    frozen_cases = list(cases("crossover"))
    for prediction in predictions:
        ledger = read(prediction)
        if (
            ledger.get("profile", "factorial")
            if isinstance(ledger, dict)
            else "factorial"
        ) != profile:
            raise ValueError("prediction profile differs from the scoring profile")
        # The first unmasked development ledger was a bare list.
        seed, series = (
            (None, ledger)
            if isinstance(ledger, list)
            else (ledger["mask_seed"], ledger["rows"])
        )
        if [(row["session"], row["case"]) for row in series] != frozen_cases:
            raise ValueError("predictions must cover the frozen crossover")
        if seed in seeds:
            raise ValueError("each scoring condition needs a distinct mask seed")
        seeds.add(seed)
        streams.extend((seed, row) for row in series)
    if None in seeds and len(seeds) > 1:
        raise ValueError("score full and masked telemetry separately")
    for seed, row in streams:
        label = read(
            evaluator / row["session"] / row["case"] / "evaluator" / "truth.json"
        )
        if label["scenario"] != "sustained":
            continue
        detected = next(
            (
                entry
                for entry in row["alerts"]
                if entry["alert"]["service"]["name"] == label["monitor"]
                and datetime.fromisoformat(label["changed_at"])
                <= datetime.fromisoformat(entry["alert"]["detected_at"])
                < datetime.fromisoformat(label["restored_at"])
            ),
            None,
        )
        service = label["culprit"]
        reports = detected["methods"] if detected else {}
        if reports and reports.keys() != methods.keys():
            raise ValueError("prediction does not contain all required policy reports")
        fallback_calls = reports.get("trace_fallback", {}).get("calls", [])
        rows.append(
            {
                "session": row["session"],
                "case": row["case"],
                "culprit": service,
                "mask_seed": seed,
                "detected": detected is not None,
                "ranks": {
                    method: _rank(reports.get(method), service) for method in methods
                },
                "top_candidates": {
                    method: report["candidates"][0]["service"]["name"]
                    if not report["abstained"]
                    else None
                    for method, report in reports.items()
                },
                "trace_target": next(
                    (
                        call["service"]["name"]
                        for call in reports.get("raw_trace", {}).get("calls", [])
                        if call["signal"] == "traces"
                    ),
                    None,
                ),
                "trace_support": {
                    method: any(
                        candidate["service"]["name"] == trace["service"]["name"]
                        and trace["evidence"] in candidate["evidence"]
                        for trace in report["calls"]
                        if trace["signal"] == "traces" and trace["evidence"] is not None
                        for candidate in report["candidates"]
                    )
                    for method, report in reports.items()
                },
                "denied_metric_services": [
                    call["service"]["name"]
                    for call in fallback_calls[:4]
                    if call["signal"] == "metrics" and call["status"] == "unavailable"
                ],
                "last_calls": {
                    method: {
                        "signal": report["calls"][-1]["signal"],
                        "service": report["calls"][-1]["service"]["name"],
                        "status": report["calls"][-1]["status"],
                    }
                    for method, report in reports.items()
                    if report["calls"]
                },
            }
        )
    groups = {
        service: [row for row in rows if row["culprit"] == service]
        for service in sorted({row["culprit"] for row in rows})
    }
    if sorted(map(len, groups.values())) != [4 * len(seeds)] * 2:
        raise ValueError("expected four sustained injections per service")
    groups["all"] = rows
    summaries = {}
    for group, entries in groups.items():
        summaries[group] = {}
        for method in methods:
            ranks = [entry["ranks"][method] for entry in entries]
            baseline = [entry["ranks"]["raw_fixed"] for entry in entries]
            pairs = list(zip(baseline, ranks, strict=True))
            summaries[group][method] = {
                "incidents": len(entries),
                "top_1": sum(rank == 1 for rank in ranks),
                "mrr": sum(1 / rank for rank in ranks if rank) / len(entries),
                "rescues": sum(old != 1 and new == 1 for old, new in pairs),
                "harms": sum(old == 1 and new != 1 for old, new in pairs),
            }
            if profile == "availability":
                challenger = [entry["ranks"]["raw_trace"] for entry in entries]
                summaries[group][method]["rescues_vs_challenger"] = sum(
                    old != 1 and new == 1
                    for old, new in zip(challenger, ranks, strict=True)
                )
                summaries[group][method]["harms_vs_challenger"] = sum(
                    old == 1 and new != 1
                    for old, new in zip(challenger, ranks, strict=True)
                )
    write(
        output,
        {
            "profile": profile,
            "mask_seeds": sorted(seed for seed in seeds if seed is not None),
            "summaries": summaries,
            "rows": rows,
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prediction = commands.add_parser("predict")
    prediction.add_argument("--source", type=Path, required=True)
    prediction.add_argument("--output", type=Path, required=True)
    prediction.add_argument("--mask-seed", type=int)
    prediction.add_argument("--profile", choices=_PROFILES, default="factorial")
    scoring = commands.add_parser("score")
    scoring.add_argument("--predictions", type=Path, required=True, action="append")
    scoring.add_argument("--evaluator", type=Path, required=True)
    scoring.add_argument("--output", type=Path, required=True)
    scoring.add_argument("--profile", choices=_PROFILES, default="factorial")
    arguments = parser.parse_args()
    if arguments.command == "predict":
        predict(
            arguments.source, arguments.output, arguments.mask_seed, arguments.profile
        )
    else:
        score(
            arguments.predictions,
            arguments.evaluator,
            arguments.output,
            arguments.profile,
        )
