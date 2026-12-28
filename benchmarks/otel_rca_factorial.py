"""Compare five-query policies with pre-recorded, label-free incident bundles."""

import argparse
from datetime import datetime
from pathlib import Path

from otel_demo_e2e import cases
from otel_replay_windows import ReplayWindows
from re2_ob_rca import read, write

_AVAILABILITY_POLICIES = {
    "raw_fixed": (False, "fixed"),
    "raw_trace": (False, "trace-challenger"),
    "trace_fallback": (False, "trace-fallback"),
}
_PROFILES = {
    "factorial": {
        "raw_fixed": (False, "fixed"),
        "attributes_fixed": (True, "fixed"),
        "raw_trace": (False, "trace-challenger"),
        "attributes_trace": (True, "trace-challenger"),
    },
    "availability": _AVAILABILITY_POLICIES,
    "inventory": _AVAILABILITY_POLICIES,
}
_DETECTION_FAILURES = 2
_QUERIES = 5
_EXPANDED = (
    "cart",
    "currency",
    "flagd",
    "frontend",
    "product-catalog",
    "recommendation",
)
_INVENTORY_MASKS = (4101, 4102, 4103, 4104, 4105)
_CONDITIONS = {"full": (None,), "masked": _INVENTORY_MASKS}


def predict(
    source: Path,
    destination: Path,
    mask_seed: int | None,
    profile: str,
    rotation: int = 0,
) -> None:
    from siops.agent.evidence import EvidenceStore
    from siops.agent.investigation import Investigator, Policy
    from siops.agent.tools import InvestigationTools
    from siops.rca.rankers import service_key
    from siops.telemetry import TimeWindow
    from siops.telemetry.replay import ReplayReader

    if not 0 <= rotation < len(_EXPANDED) or (rotation and profile != "inventory"):
        raise ValueError("service rotation is only supported by the expanded inventory")
    destination.mkdir()
    rows = []
    for index, (session, case) in enumerate(cases("crossover"), 1):
        recorded = source / session / case / str(_DETECTION_FAILURES)
        triage = ReplayWindows.read(recorded)
        if triage.failures != _DETECTION_FAILURES or triage.window_seconds != 30:
            raise ValueError("expected the fixed detector and 30-second windows")
        runs = []
        for entry in triage.entries:
            reports = {}
            service_order = ()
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
                priorities = None
                if profile == "inventory":
                    ordered = sorted(inventory, key=service_key)
                    if tuple(service.name for service in ordered) != _EXPANDED:
                        raise ValueError(
                            f"unexpected expanded services in {session}/{case}: {ordered}"
                        )
                    ordered = ordered[rotation:] + ordered[:rotation]
                    service_order = tuple(service.name for service in ordered)
                    priorities = {
                        service: float(len(ordered) - index)
                        for index, service in enumerate(ordered)
                    }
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
                    ).run(
                        tools,
                        inventory,
                        reference=reference,
                        incident=cutoff,
                        priorities=priorities,
                    )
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
                if profile == "inventory" and (
                    any(len(calls) != _QUERIES for calls in call_comparison.values())
                    or tuple(call[0]["name"] for call in fixed) != service_order[:5]
                    or any(call[1] != "metrics" for call in fixed)
                ):
                    raise ValueError(
                        "expanded inventory did not spend the locked budget"
                    )
            runs.append(
                {
                    "id": entry.incident_id,
                    "alert": entry.alert.model_dump(mode="json"),
                    "status": entry.status,
                    "methods": reports,
                    **(
                        {"service_order": service_order}
                        if profile == "inventory"
                        else {}
                    ),
                }
            )
        rows.append({"session": session, "case": case, "alerts": runs})
        print(f"{session}/{case}: {len(runs)} alerts", flush=True)
    write(
        destination / "predictions.json",
        {
            "profile": profile,
            "mask_seed": mask_seed,
            "rows": rows,
            **({"rotation": rotation} if profile == "inventory" else {}),
        },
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
    rotations = set()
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
        if profile == "inventory":
            rotations.add(ledger["rotation"])
        streams.extend((seed, row) for row in series)
    if profile == "inventory" and len(rotations) != 1:
        raise ValueError("score each service order separately")
    rotation = next(iter(rotations), 0)
    service_order = _EXPANDED[rotation:] + _EXPANDED[:rotation]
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
        if (
            profile == "inventory"
            and reports
            and tuple(detected["service_order"]) != service_order
        ):
            raise ValueError("prediction order differs from the frozen rotation")
        inventory_fields = (
            {
                "service_order": service_order,
                "culprit_metric_slot": service_order.index(service) + 1,
                "culprit_calls": {
                    method: [
                        {
                            "number": call["number"],
                            "signal": call["signal"],
                            "status": call["status"],
                        }
                        for call in report["calls"]
                        if call["service"]["name"] == service
                    ]
                    for method, report in reports.items()
                },
                "abstentions": {
                    method: report["abstained"] for method, report in reports.items()
                },
                "query_counts": {
                    method: len(report["calls"]) for method, report in reports.items()
                },
            }
            if profile == "inventory"
            else {}
        )
        rows.append(
            {
                "session": row["session"],
                "case": row["case"],
                "culprit": service,
                "mask_seed": seed,
                "detected": detected is not None,
                **inventory_fields,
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
    write(
        output,
        {
            "profile": profile,
            **({"rotation": rotation} if profile == "inventory" else {}),
            "mask_seeds": sorted(seed for seed in seeds if seed is not None),
            "summaries": _summarize(groups, profile),
            "rows": rows,
        },
    )


def _summarize(groups, profile: str):
    summaries = {}
    for group, entries in groups.items():
        summaries[group] = {}
        for method in _PROFILES[profile]:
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
            if profile != "factorial":
                challenger = [entry["ranks"]["raw_trace"] for entry in entries]
                summaries[group][method]["rescues_vs_challenger"] = sum(
                    old != 1 and new == 1
                    for old, new in zip(challenger, ranks, strict=True)
                )
                summaries[group][method]["harms_vs_challenger"] = sum(
                    old == 1 and new != 1
                    for old, new in zip(challenger, ranks, strict=True)
                )
            if profile == "inventory":
                summaries[group][method].update(
                    {
                        "queries": sum(
                            entry["query_counts"].get(method, 0) for entry in entries
                        ),
                        "culprit_queried": sum(
                            bool(entry["culprit_calls"].get(method))
                            for entry in entries
                        ),
                        "culprit_ok": sum(
                            any(
                                call["status"] == "ok"
                                for call in entry["culprit_calls"].get(method, [])
                            )
                            for entry in entries
                        ),
                        "rankings_emitted": sum(
                            not entry["abstentions"].get(method, True)
                            for entry in entries
                        ),
                    }
                )
    return summaries


def _inventory_path(directory: Path, seed: int | None) -> Path:
    return directory / (str(seed) if seed is not None else "full")


def inventory_predict(source: Path, output: Path) -> None:
    output.mkdir()
    for rotation in range(len(_EXPANDED)):
        root = output / f"rotation-{rotation}"
        root.mkdir()
        for seeds in _CONDITIONS.values():
            for seed in seeds:
                predict(
                    source, _inventory_path(root, seed), seed, "inventory", rotation
                )


def inventory_score(predictions: Path, evaluator: Path, output: Path) -> None:
    results = {}
    for condition, seeds in _CONDITIONS.items():
        expected_seeds = [seed for seed in seeds if seed is not None]
        scores = []
        rows = []
        for rotation in range(len(_EXPANDED)):
            root = predictions / f"rotation-{rotation}"
            paths = [_inventory_path(root, seed) / "predictions.json" for seed in seeds]
            scored_path = root / f"{condition}.json"
            score(paths, evaluator, scored_path, "inventory")
            scored = read(scored_path)
            if scored["rotation"] != rotation:
                raise ValueError(
                    "scored rotation does not match the prediction directory"
                )
            if scored["mask_seeds"] != expected_seeds:
                raise ValueError(
                    "scored seeds differ from the locked inventory comparison"
                )
            scores.append(scored)
            rows.extend(scored["rows"])
        groups = {
            "all": rows,
            "culprit_in_first_four": [
                row for row in rows if row["culprit_metric_slot"] <= 4
            ],
            "culprit_is_fifth": [
                row for row in rows if row["culprit_metric_slot"] == 5
            ],
            "culprit_is_sixth": [
                row for row in rows if row["culprit_metric_slot"] == 6
            ],
        }
        native_count = len(scores[0]["rows"])
        if [len(entries) for entries in groups.values()] != [
            6 * native_count,
            4 * native_count,
            native_count,
            native_count,
        ]:
            raise ValueError("rotations did not balance the culprit positions")
        results[condition] = {
            "rotations": scores,
            "summaries": _summarize(groups, "inventory"),
        }
    write(output, {"profile": "inventory", "conditions": results})


def inventory_study(source: Path, evaluator: Path, output: Path) -> None:
    inventory_predict(source, output)
    inventory_score(output, evaluator, output / "results.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prediction = commands.add_parser("predict")
    prediction.add_argument("--source", type=Path, required=True)
    prediction.add_argument("--output", type=Path, required=True)
    prediction.add_argument("--mask-seed", type=int)
    prediction.add_argument("--profile", choices=_PROFILES, default="factorial")
    prediction.add_argument(
        "--rotation", type=int, choices=range(len(_EXPANDED)), default=0
    )
    scoring = commands.add_parser("score")
    scoring.add_argument("--predictions", type=Path, required=True, action="append")
    scoring.add_argument("--evaluator", type=Path, required=True)
    scoring.add_argument("--output", type=Path, required=True)
    scoring.add_argument("--profile", choices=_PROFILES, default="factorial")
    study = commands.add_parser("inventory-study")
    study.add_argument("--source", type=Path, required=True)
    study.add_argument("--evaluator", type=Path, required=True)
    study.add_argument("--output", type=Path, required=True)
    study_predict = commands.add_parser("inventory-predict")
    study_predict.add_argument("--source", type=Path, required=True)
    study_predict.add_argument("--output", type=Path, required=True)
    study_score = commands.add_parser("inventory-score")
    study_score.add_argument("--predictions", type=Path, required=True)
    study_score.add_argument("--evaluator", type=Path, required=True)
    study_score.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    if arguments.command == "predict":
        predict(
            arguments.source,
            arguments.output,
            arguments.mask_seed,
            arguments.profile,
            arguments.rotation,
        )
    elif arguments.command == "score":
        score(
            arguments.predictions,
            arguments.evaluator,
            arguments.output,
            arguments.profile,
        )
    elif arguments.command == "inventory-predict":
        inventory_predict(arguments.source, arguments.output)
    elif arguments.command == "inventory-score":
        inventory_score(arguments.predictions, arguments.evaluator, arguments.output)
    else:
        inventory_study(arguments.source, arguments.evaluator, arguments.output)
