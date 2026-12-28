"""Paired RE2-OB telemetry robustness predictions and evaluator scoring."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import timedelta
from functools import partial
from hashlib import sha256
from pathlib import Path
from random import Random
from statistics import median, quantiles
from time import monotonic

from re2_ob_rca import read, write


def tasks(manifest, split):
    return [
        (row["id"], row["split"], regime, seed)
        for row in manifest["cases"]
        if split == "all" or row["split"] == split
        for regime in manifest["regimes"]
        for seed in regime["seeds"]
    ]


def predict_case(bundles, outputs, settings, task):
    from siops.agent.evidence import EvidenceStore
    from siops.agent.investigation import Investigator, Policy
    from siops.agent.tools import InvestigationTools
    from siops.telemetry import Signal, TimeWindow
    from siops.telemetry.replay import ReplayReader

    case, split, regime, seed = task
    reader = ReplayReader.from_bundle(bundles / case)
    if reader.incident.incident_id != case:
        raise ValueError("bundle ID does not match the public manifest")
    if regime["percent"]:
        reader = reader.with_missing_telemetry(seed=seed, percent=regime["percent"])
    if regime["drop"]:
        reader = reader.with_dropped_signals(
            Signal(signal) for signal in regime["drop"]
        )
    start, end = reader.incident.observation_start, reader.incident.observation_end
    middle = start + (end - start) / 2
    width = timedelta(seconds=settings["window_seconds"])
    reference = TimeWindow(start=max(start, middle - width), end=middle)
    incident = TimeWindow(start=middle, end=min(end, middle + width))
    services = reader.get_services().records
    methods = {}
    policies = (
        settings["policies"]
        if (int(case.split("-")[1]) + seed) % 2
        else reversed(settings["policies"])
    )
    for policy in policies:
        store = EvidenceStore(
            outputs / "evidence" / regime["name"] / case / str(seed) / policy
        )
        tools = InvestigationTools(
            reader,
            reader.incident,
            services,
            store,
            max_queries=settings["queries"],
            timeout_seconds=settings["timeout_seconds"],
            as_of=incident.end,
        )
        began = monotonic()
        report = Investigator(Policy(policy)).run(
            tools, services, reference=reference, incident=incident
        )
        methods[policy] = {
            "report": report.model_dump(mode="json"),
            "elapsed_seconds": monotonic() - began,
        }
    return {
        "id": case,
        "split": split,
        "regime": regime["name"],
        "seed": seed,
        "methods": methods,
    }


def predict(args):
    manifest = read(args.manifest)
    work = tasks(manifest, args.split)
    if not work:
        raise ValueError("the selected split has no cases")
    args.output.mkdir(parents=True, exist_ok=False)
    rows = []
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        for index, row in enumerate(
            pool.map(
                partial(predict_case, args.bundles, args.output, manifest["settings"]),
                work,
            ),
            1,
        ):
            rows.append(row)
            if index % 90 == 0:
                print(f"Predicted {index}/{len(work)} paired conditions", flush=True)
    write(
        args.output / "predictions.json",
        {
            "manifest_sha256": sha256(args.manifest.read_bytes()).hexdigest(),
            "split": args.split,
            "rows": rows,
        },
    )


def _evaluate(row, label, policy):
    method = row["methods"][policy]
    report = method["report"]
    candidates = report["candidates"] if not report["abstained"] else []
    rank = next(
        (
            index
            for index, entry in enumerate(candidates, 1)
            if entry["service"]["name"] == label["service"]
        ),
        None,
    )
    confidence = (
        (candidates[0]["score"] - candidates[1]["score"]) / candidates[0]["score"]
        if len(candidates) >= 2
        else 0.0
    )
    calls = report["calls"]
    matching = [call for call in calls if call["service"]["name"] == label["service"]]
    failure = "correct"
    if rank != 1:
        if not candidates:
            failure = "abstained"
        elif not matching:
            failure = "culprit_unqueried"
        elif not any(call["status"] == "ok" for call in matching):
            failure = "culprit_unavailable_or_empty"
        elif rank is None:
            failure = "culprit_without_positive_evidence"
        else:
            failure = "culprit_below_first"
    return {
        "group": label["group"],
        "rank": rank,
        "emitted": bool(candidates),
        "confidence": confidence,
        "elapsed_seconds": method["elapsed_seconds"],
        "queries": len(calls),
        "unavailable": sum(call["status"] == "unavailable" for call in calls),
        "tokens": report["model_tokens"],
        "failure": failure,
    }


def _summarize(rows, thresholds):
    n = len(rows)
    delays = [row["elapsed_seconds"] for row in rows]
    curve = []
    for threshold in thresholds:
        accepted = [
            entry
            for entry in rows
            if entry["emitted"] and entry["confidence"] >= threshold
        ]
        curve.append(
            {
                "threshold": threshold,
                "coverage": len(accepted) / n,
                "risk": sum(row["rank"] != 1 for row in accepted) / len(accepted)
                if accepted
                else None,
            }
        )
    return {
        "pairs": n,
        "top_1": sum(row["rank"] == 1 for row in rows) / n,
        "mrr": sum(1 / row["rank"] for row in rows if row["rank"]) / n,
        "coverage": sum(row["emitted"] for row in rows) / n,
        "median_seconds": median(delays),
        "p95_seconds": quantiles(delays, n=20, method="inclusive")[18]
        if n > 1
        else delays[0],
        "queries": sum(row["queries"] for row in rows),
        "unavailable": sum(row["unavailable"] for row in rows),
        "model_tokens": sum(row["tokens"] for row in rows),
        "failures": dict(Counter(row["failure"] for row in rows)),
        "risk_coverage": curve,
    }


def _paired_interval(fixed, coverage):
    groups = defaultdict(lambda: [0, 0])
    for a, b in zip(fixed, coverage, strict=True):
        group = groups[a["group"]]
        group[0] += int(b["rank"] == 1) - int(a["rank"] == 1)
        group[1] += 1
    rng = Random(4101)
    samples = []
    for _ in range(2000):
        drawn = rng.choices(list(groups.values()), k=len(groups))
        samples.append(
            sum(group[0] for group in drawn) / sum(group[1] for group in drawn)
        )
    samples.sort()
    return {
        "clusters": len(groups),
        "delta_top_1": sum(g[0] for g in groups.values()) / len(fixed),
        "cluster_bootstrap_95": [samples[49], samples[1949]],
    }


def score(args):
    manifest = read(args.manifest)
    prediction = read(args.predictions)
    if sha256(args.manifest.read_bytes()).hexdigest() != prediction["manifest_sha256"]:
        raise ValueError("manifest does not match the frozen prediction ledger")
    rows = prediction["rows"]
    expected = [
        (case, split, regime["name"], seed)
        for case, split, regime, seed in tasks(manifest, prediction["split"])
    ]
    if [(r["id"], r["split"], r["regime"], r["seed"]) for r in rows] != expected:
        raise ValueError("prediction ledger does not match the manifest order")
    labels = {row["id"]: row for row in read(args.labels)}
    results = {}
    for split in sorted({row["split"] for row in rows} | {"all"}):
        results[split] = {}
        for regime in manifest["regimes"]:
            matched = [
                r
                for r in rows
                if r["regime"] == regime["name"]
                and (split == "all" or r["split"] == split)
            ]
            scored = {
                policy: [_evaluate(row, labels[row["id"]], policy) for row in matched]
                for policy in manifest["settings"]["policies"]
            }
            results[split][regime["name"]] = {
                "methods": {
                    key: _summarize(value, manifest["settings"]["thresholds"])
                    for key, value in scored.items()
                },
                "paired_coverage_minus_fixed": _paired_interval(
                    scored["fixed"], scored["coverage"]
                ),
            }
    write(
        args.output,
        {"manifest_sha256": prediction["manifest_sha256"], "conditions": results},
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    run = modes.add_parser("predict")
    for name in ("bundles", "manifest", "output"):
        run.add_argument(f"--{name}", required=True, type=Path)
    run.add_argument(
        "--split", default="all", choices=["all", "train", "validation", "test"]
    )
    run.add_argument("--jobs", default=4, type=int)
    run.set_defaults(action=predict)
    scoring = modes.add_parser("score")
    for name in ("manifest", "predictions", "labels", "output"):
        scoring.add_argument(f"--{name}", required=True, type=Path)
    scoring.set_defaults(action=score)
    args = parser.parse_args()
    args.action(args)


if __name__ == "__main__":
    main()
