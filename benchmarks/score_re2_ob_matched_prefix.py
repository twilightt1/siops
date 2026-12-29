"""Score the RE2-OB matched-prefix replay from its legacy evaluator index."""

import argparse
import json
from collections import Counter
from dataclasses import replace
from pathlib import Path

from siops.agent.investigation import InvestigationReport
from siops.benchmark import (
    BenchmarkGroup,
    BenchmarkGroups,
    BenchmarkLabel,
    BenchmarkLabels,
    PredictionLedger,
    score_benchmark,
)
from siops.telemetry import Availability, ServiceId


def compare_acquisition(
    ledger: PredictionLedger, targets: dict[str, frozenset[ServiceId]]
) -> dict[str, dict[str, int]]:
    paired = {
        (row.case_id, row.condition, row.seed): row
        for row in ledger.predictions
        if row.arm == "adaptive-prefix"
    }
    by_condition: dict[str, Counter[str]] = {
        condition.name: Counter() for condition in ledger.manifest.conditions
    }
    for fixed in ledger.predictions:
        if fixed.arm != "fixed-prefix":
            continue
        adaptive = paired[fixed.case_id, fixed.condition, fixed.seed]
        if not isinstance(fixed.report, InvestigationReport) or not isinstance(
            adaptive.report, InvestigationReport
        ):
            raise ValueError("matched-prefix arms must use agent reports")
        fixed_calls = fixed.report.calls
        adaptive_calls = adaptive.report.calls
        counts = by_condition[fixed.condition]
        causes = targets[fixed.case_id]
        counts["pairs"] += 1
        counts["matched_prefix"] += (
            len(fixed_calls) >= 4
            and len(adaptive_calls) >= 4
            and tuple(replace(call, elapsed_seconds=0) for call in fixed_calls[:4])
            == tuple(replace(call, elapsed_seconds=0) for call in adaptive_calls[:4])
        )
        for arm, calls in (("fixed", fixed_calls), ("adaptive", adaptive_calls)):
            counts[f"{arm}_culprit_queried"] += any(
                call.service in causes for call in calls
            )
            counts[f"{arm}_culprit_ok"] += any(
                call.service in causes
                and call.status is Availability.OK
                and not call.late
                for call in calls
            )
        if len(fixed_calls) == len(adaptive_calls) == 5:
            counts["both_fifth_calls"] += 1
            left, right = fixed_calls[-1], adaptive_calls[-1]
            counts["different_fifth_cell"] += (left.service, left.signal) != (
                right.service,
                right.signal,
            )
            counts["fixed_fifth_culprit"] += left.service in causes
            counts["adaptive_fifth_culprit"] += right.service in causes
    return {condition: dict(counts) for condition, counts in by_condition.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("predictions", type=Path)
    parser.add_argument(
        "labels", type=Path, help="Evaluator index from prepare_re2_ob.py."
    )
    parser.add_argument(
        "output", type=Path, help="New directory for scores and diagnostics."
    )
    options = parser.parse_args()

    ledger = PredictionLedger.model_validate_json(options.predictions.read_bytes())
    label_rows = [
        row for row in json.loads(options.labels.read_bytes()) if row["split"] == "test"
    ]
    index = {row["id"]: row for row in label_rows}
    case_ids = tuple(case.id for case in ledger.manifest.cases)
    frozen = json.loads(Path(__file__).with_name("re2_ob_test_ids.json").read_bytes())
    if (
        list(case_ids) != frozen
        or len(index) != len(label_rows)
        or set(index) != set(frozen)
    ):
        raise ValueError(
            "predictions and evaluator index must match the frozen RE2-OB test split"
        )

    group_names = {
        group: f"service-fault-{number:02d}"
        for number, group in enumerate(
            sorted({row["group"] for row in index.values()}), 1
        )
    }
    groups = BenchmarkGroups(
        cases=tuple(
            BenchmarkGroup(id=case_id, group=group_names[index[case_id]["group"]])
            for case_id in case_ids
        )
    )
    labels = BenchmarkLabels(
        cases=tuple(
            BenchmarkLabel(
                id=case_id, services=(ServiceId(name=index[case_id]["service"]),)
            )
            for case_id in case_ids
        )
    )
    scores = score_benchmark(
        ledger, labels, groups=groups, bootstrap_resamples=10_000, bootstrap_seed=4101
    )
    diagnostics = compare_acquisition(ledger, labels.targets_for(case_ids))

    options.output.mkdir()
    (options.output / "scores.json").write_text(
        scores.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    (options.output / "acquisition.json").write_text(
        json.dumps(diagnostics, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
