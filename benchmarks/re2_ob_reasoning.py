"""Compare local LLM-only and hybrid decisions on identical public evidence."""

import argparse
import json
from pathlib import Path
from time import monotonic

from re2_ob_rca import read, write


def predict(args):
    from siops.agent.evidence import EvidenceStore
    from siops.agent.investigation import InvestigationReport
    from siops.agent.reasoning import OllamaReasoner, ReasoningMode
    from siops.agent.workflow import InvestigationWorkflow
    from siops.telemetry import TimeWindow

    original = read(args.predictions)
    if args.regime:
        if args.manifest is None or args.policy not in {"fixed", "coverage"}:
            raise ValueError("a robustness run requires its manifest and policy")
        from hashlib import sha256

        if (
            original["manifest_sha256"]
            != sha256(args.manifest.read_bytes()).hexdigest()
        ):
            raise ValueError("robustness manifest does not match the predictions")
        cases = [
            row["id"] for row in read(args.manifest)["cases"] if row["split"] == "test"
        ]
        rows = [
            row
            for row in original["rows"]
            if row["regime"] == args.regime
            and row["split"] == "test"
            and row["seed"] == args.seed
        ]
    else:
        rows = [row for row in original["rows"] if row["seed"] == args.seed]
        cases = original["cases"]
    if not rows or [row["id"] for row in rows] != cases:
        raise ValueError("expected the complete frozen case list for this condition")
    model = OllamaReasoner(args.model)
    root = args.predictions.parent / "evidence"
    if args.regime:
        root /= args.regime
    with args.output.open("x", encoding="utf-8") as handle:
        for index, row in enumerate(rows):
            case = row["id"]
            method = row["methods"][args.policy] if args.regime else None
            observed = InvestigationReport.model_validate(
                method["report"] if method else row["policies"][args.policy]
            )
            store = EvidenceStore(root / case / str(args.seed) / args.policy)
            window = observed.calls[0].window
            middle = window.start + (window.end - window.start) / 2
            reference = TimeWindow(start=window.start, end=middle)
            incident = TimeWindow(start=middle, end=window.end)
            decisions = {}
            modes = list(ReasoningMode)
            if index % 2:
                modes.reverse()
            for mode in modes:
                started = monotonic()
                result = InvestigationWorkflow(model, mode=mode).reason_from_report(
                    observed,
                    store,
                    reference=reference,
                    incident=incident,
                    timeout=max(args.timeout - method["elapsed_seconds"], 0.0)
                    if method
                    else args.timeout,
                )
                decisions[mode.value] = {
                    **result.model_dump(mode="json"),
                    "elapsed_seconds": monotonic() - started,
                }
            deterministic = (
                observed.candidates[0].service.name
                if not observed.abstained and observed.candidates
                else None
            )
            handle.write(
                json.dumps(
                    {
                        "id": case,
                        "seed": args.seed,
                        "model": args.model,
                        "policy": args.policy,
                        "regime": args.regime,
                        "deterministic": deterministic,
                        "decisions": decisions,
                    },
                    allow_nan=False,
                )
                + "\n"
            )
            handle.flush()
            print(
                case,
                [(key, value["outcome"]) for key, value in decisions.items()],
                flush=True,
            )


def score(args):
    rows = [
        json.loads(line)
        for line in args.predictions.read_text(encoding="utf-8").splitlines()
    ]
    cases = read(args.cases or args.manifest)
    if args.manifest:
        cases = [row["id"] for row in cases["cases"] if row["split"] == "test"]
    if not rows or [row["id"] for row in rows] != cases:
        raise ValueError("predictions must cover the frozen case list in order")
    conditions = {
        (row["model"], row["policy"], row["seed"], row.get("regime")) for row in rows
    }
    if len(conditions) != 1:
        raise ValueError("predictions must share one model, policy and condition")
    labels = {row["id"]: row["service"] for row in read(args.labels)}
    modes = sorted(rows[0]["decisions"])
    results = {
        mode: {
            "correct": 0,
            "supported": 0,
            "tokens": 0,
            "elapsed_seconds": 0.0,
            "outcomes": {},
        }
        for mode in modes
    }
    deterministic = 0
    for row in rows:
        label = labels[row["id"]]
        deterministic += row["deterministic"] == label
        for mode in modes:
            decision = row["decisions"][mode]
            result = results[mode]
            candidate = decision["candidate"]
            result["supported"] += candidate is not None
            result["correct"] += candidate is not None and candidate["name"] == label
            result["tokens"] += (
                decision["prompt_tokens"] + decision["completion_tokens"]
            )
            result["elapsed_seconds"] += decision["elapsed_seconds"]
            outcome = decision["outcome"]
            result["outcomes"][outcome] = result["outcomes"].get(outcome, 0) + 1
    write(
        args.output,
        {
            "cases": len(rows),
            "model": rows[0]["model"],
            "policy": rows[0]["policy"],
            "seed": rows[0]["seed"],
            "regime": rows[0].get("regime"),
            "deterministic_correct": deterministic,
            "decisions": results,
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    run = modes.add_parser("predict")
    run.add_argument("--predictions", required=True, type=Path)
    run.add_argument("--output", required=True, type=Path)
    run.add_argument("--model", required=True)
    run.add_argument("--seed", default=4101, type=int)
    run.add_argument(
        "--policy", default="fixed", choices=["fixed", "coverage", "adaptive"]
    )
    run.add_argument("--timeout", default=60, type=float)
    run.add_argument("--regime")
    run.add_argument("--manifest", type=Path)
    run.set_defaults(action=predict)
    scoring = modes.add_parser("score")
    for name in ("predictions", "labels", "output"):
        scoring.add_argument(f"--{name}", required=True, type=Path)
    cases = scoring.add_mutually_exclusive_group(required=True)
    cases.add_argument("--cases", type=Path)
    cases.add_argument("--manifest", type=Path)
    scoring.set_defaults(action=score)
    args = parser.parse_args()
    args.action(args)


if __name__ == "__main__":
    main()
