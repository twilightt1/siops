"""Matched fixed/adaptive development runs with separate label scoring."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import timedelta
from functools import partial
from pathlib import Path

from re2_ob_rca import read, write


def predict_pair(bundles, output, pair):
    from siops.agent.evidence import EvidenceStore
    from siops.agent.investigation import Investigator, Policy
    from siops.agent.tools import InvestigationTools
    from siops.telemetry import TimeWindow
    from siops.telemetry.replay import ReplayReader

    case_id, seed = pair
    reader = ReplayReader.from_bundle(bundles / case_id).with_missing_telemetry(
        seed=seed
    )
    incident_metadata = reader.incident
    if incident_metadata.incident_id != case_id:
        raise ValueError("bundle ID does not match the evaluation manifest")
    middle = (
        incident_metadata.observation_start
        + (incident_metadata.observation_end - incident_metadata.observation_start) / 2
    )
    reference = TimeWindow(start=middle - timedelta(seconds=60), end=middle)
    incident = TimeWindow(start=middle, end=middle + timedelta(seconds=60))
    services = reader.get_services().records
    reports = {}
    for policy in Policy:
        artifacts = EvidenceStore(
            output / "evidence" / case_id / str(seed) / policy.value
        )
        tools = InvestigationTools(
            reader,
            incident_metadata,
            services,
            artifacts,
            max_queries=5,
            timeout_seconds=30,
            as_of=incident.end,
        )
        reports[policy.value] = (
            Investigator(policy)
            .run(tools, services, reference=reference, incident=incident)
            .model_dump(mode="json")
        )
    return {"id": case_id, "seed": seed, "policies": reports}


def predict(args):
    cases = read(args.cases)
    if (
        not cases
        or len(cases) != len(set(cases))
        or any(not item.startswith("ob-") or not item[3:].isdigit() for item in cases)
    ):
        raise ValueError("expected unique opaque RE2-OB case IDs")
    args.output.mkdir(parents=True, exist_ok=False)
    seeds = [4101, 4102, 4103, 4104, 4105]
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        rows = list(
            pool.map(
                partial(predict_pair, args.bundles, args.output),
                [(case, seed) for case in cases for seed in seeds],
            )
        )
    write(
        args.output / "predictions.json", {"cases": cases, "seeds": seeds, "rows": rows}
    )


def score(args):
    labels = {row["id"]: row["service"] for row in read(args.labels)}
    rows = read(args.predictions)["rows"]
    policies = sorted(rows[0]["policies"])
    result = {
        name: {
            "correct": 0,
            "ranked": 0,
            "reciprocal": 0.0,
            "queries": 0,
            "unavailable": 0,
            "tokens": 0,
            "culprit_queried": 0,
            "culprit_ok": 0,
        }
        for name in policies
    }
    changed_queries = {policy: 0 for policy in policies if policy != "fixed"}
    for row in rows:
        signatures = {}
        for policy in policies:
            report = row["policies"][policy]
            calls = report["calls"]
            ranking = (
                [entry["service"]["name"] for entry in report["candidates"]]
                if not report["abstained"]
                else []
            )
            signatures[policy] = {
                (tuple(sorted(call["service"].items())), call["signal"])
                for call in calls
            }
            rank = next(
                (
                    index
                    for index, service in enumerate(ranking, 1)
                    if service == labels[row["id"]]
                ),
                None,
            )
            totals = result[policy]
            totals["ranked"] += bool(ranking)
            totals["correct"] += rank == 1
            totals["reciprocal"] += 1 / rank if rank else 0
            totals["queries"] += len(calls)
            totals["unavailable"] += sum(
                call["status"] == "unavailable" for call in calls
            )
            totals["tokens"] += report["model_tokens"]
            matching = [
                call for call in calls if call["service"]["name"] == labels[row["id"]]
            ]
            totals["culprit_queried"] += bool(matching)
            totals["culprit_ok"] += any(call["status"] == "ok" for call in matching)
        for policy in changed_queries:
            changed_queries[policy] += signatures[policy] != signatures["fixed"]
    for totals in result.values():
        totals["top_1"] = totals["correct"] / len(rows)
        totals["mrr"] = totals.pop("reciprocal") / len(rows)
        totals["coverage"] = totals["ranked"] / len(rows)
    write(
        args.output,
        {
            "incident_seed_pairs": len(rows),
            "changed_query_sets_vs_fixed": changed_queries,
            "policies": result,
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
    scoring = modes.add_parser("score")
    for name in ("predictions", "labels", "output"):
        scoring.add_argument(f"--{name}", required=True, type=Path)
    scoring.set_defaults(action=score)
    args = parser.parse_args()
    args.action(args)


if __name__ == "__main__":
    main()
