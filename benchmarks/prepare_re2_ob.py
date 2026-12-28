"""Recreate the frozen RE2-OB bundles and separate scorer index from Parquet."""

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path
from random import Random

from re2_ob_rca import read, write

from siops.adapters.rcaeval import export_re2_ob_bundle, read_re2_ob_ground_truth


def build_index(source: Path) -> list[dict[str, str | int]]:
    groups: dict[str, list[tuple[Path, str, str, int]]] = defaultdict(list)
    for directory in sorted(source.glob("re2ob_*")):
        label = read_re2_ob_ground_truth(directory, incident_id="index")
        groups[label.fault_type].append(
            (directory, label.root_service.name, label.fault_type, label.repetition)
        )
    rng = Random(73101)
    if len(groups) != 6:
        raise ValueError("expected RE2-OB with six fault types")
    records = []
    for _, items in sorted(groups.items()):
        repeats: dict[str, set[int]] = defaultdict(set)
        for _, service, _, repetition in items:
            repeats[service].add(repetition)
        if (
            len(repeats) != 5
            or len(items) != 15
            or any(values != {1, 2, 3} for values in repeats.values())
        ):
            raise ValueError("expected five services with three repetitions per fault")
        services = sorted(repeats)
        rng.shuffle(services)
        splits = dict(
            zip(
                services, ("train", "train", "train", "validation", "test"), strict=True
            )
        )
        records.extend((*row, splits[row[1]]) for row in items)
    rng.shuffle(records)
    return [
        {
            "id": f"ob-{index:03d}",
            "source": directory.name,
            "service": service,
            "fault": fault,
            "repetition": repetition,
            "group": f"{service}/{fault}",
            "split": split,
        }
        for index, (directory, service, fault, repetition, split) in enumerate(
            records, 1
        )
    ]


def export(source: Path, bundles: Path, row: dict[str, str | int]) -> str:
    incident_id = str(row["id"])
    export_re2_ob_bundle(
        source / str(row["source"]), bundles / incident_id, incident_id=incident_id
    )
    return incident_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--jobs", default=4, type=int)
    args = parser.parse_args()
    index = build_index(args.source)
    manifest = read(Path(__file__).with_name("re2_ob_robustness_manifest.json"))
    if [{key: row[key] for key in ("id", "split")} for row in index] != manifest[
        "cases"
    ]:
        raise ValueError("dataset does not reproduce the frozen RE2-OB split")
    bundles = args.output / "bundles"
    evaluator = args.output / "evaluator"
    args.output.mkdir(exist_ok=False)
    bundles.mkdir()
    evaluator.mkdir()
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        for done, incident_id in enumerate(
            pool.map(partial(export, args.source, bundles), index), 1
        ):
            if done % 10 == 0:
                print(
                    f"Exported {done}/{len(index)} cases through {incident_id}",
                    flush=True,
                )
    write(evaluator / "labels.json", index)


if __name__ == "__main__":
    main()
