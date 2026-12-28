"""Prepare known-incident benchmark inputs from saved triage or watch runs."""

import json
from collections.abc import Iterable
from hashlib import file_digest, sha256
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory

from siops.agent.investigation import Policy
from siops.benchmark import AgentArm, BenchmarkCase, BenchmarkManifest, ReplayCondition
from siops.telemetry import TimeWindow
from siops.triage import TriageEntry
from siops.triage_bundle import bundle_data_files, copy_alert_bundle
from siops.verification import read_triage_run


def _prepare_alert(
    run: Path, entry: TriageEntry, bundles: Path
) -> tuple[BenchmarkCase, int]:
    report = entry.investigation
    pivot = entry.alert.detected_at
    reference = TimeWindow(start=entry.window.start, end=pivot)
    incident_window = TimeWindow(start=pivot, end=entry.window.end)
    if (
        report is None
        or report.reference not in (None, reference)
        or (report.incident not in (None, incident_window))
    ):
        raise ValueError(
            f"investigation windows do not match alert {entry.incident_id}"
        )
    width = ceil(
        max(
            (pivot - reference.start).total_seconds(),
            (incident_window.end - pivot).total_seconds(),
        )
    )
    pending = bundles / ".copy"
    metadata = copy_alert_bundle(run, pending, entry)
    digest = sha256(metadata.model_dump_json(exclude={"incident_id"}).encode("utf-8"))
    digest.update(pivot.isoformat().encode("utf-8"))
    for name in bundle_data_files(metadata):
        with (pending / name).open("rb") as stream:
            digest.update(file_digest(stream, "sha256").digest())
    ident = f"case-{digest.hexdigest()[:32]}"
    if (bundles / ident).exists():
        raise ValueError("the selected runs contain a duplicate alert bundle")
    public = metadata.model_copy(update={"incident_id": ident})
    (pending / "manifest.json").write_text(
        public.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    pending.rename(bundles / ident)
    return BenchmarkCase(id=ident, incident_at=pivot), width


def prepare_triage_benchmark(runs: Iterable[Path], output: Path) -> BenchmarkManifest:
    """Copy completed captures, preserving alert cutoffs and stable content IDs."""
    sources = tuple(run.resolve(strict=True) for run in runs)
    if not sources or len(set(sources)) != len(sources):
        raise ValueError("supply one or more distinct triage runs")
    output = output.parent.resolve(strict=True) / output.name
    if any(output.is_relative_to(run) for run in sources):
        raise ValueError("benchmark preparation output must be outside the source runs")
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)

    with TemporaryDirectory(prefix=".triage-benchmark-", dir=output.parent) as work:
        staging = Path(work) / "prepared"
        bundles = staging / "bundles"
        evaluator = staging / "evaluator"
        bundles.mkdir(parents=True)
        evaluator.mkdir()
        cases = []
        mapping = []
        skipped = []
        width = 0
        for index, run in enumerate(sources, 1):
            for entry in read_triage_run(run).entries:
                origin = {"run": index, "alert_id": entry.incident_id}
                if entry.status != "investigated":
                    skipped.append(origin | {"status": entry.status})
                    continue
                case, seconds = _prepare_alert(run, entry, bundles)
                cases.append(case)
                mapping.append(origin | {"id": case.id})
                width = max(width, seconds)
        if not cases:
            raise ValueError("the selected runs contain no investigated alerts")
        manifest = BenchmarkManifest(
            cases=tuple(cases),
            conditions=(
                ReplayCondition(name="full"),
                ReplayCondition(name="mask30", mask_percent=30, seeds=(4101,)),
            ),
            arms=(
                AgentArm(name="fixed", mode="agent"),
                AgentArm(name="adaptive", mode="agent", policy=Policy.ADAPTIVE),
            ),
            window_seconds=width,
        )
        (staging / "benchmark.json").write_text(
            manifest.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
        (evaluator / "case-map.json").write_text(
            json.dumps(
                {
                    "schema_version": "0.1",
                    "runs": [str(run) for run in sources],
                    "cases": mapping,
                    "skipped": skipped,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        if output.exists() or output.is_symlink():
            raise FileExistsError(output)
        staging.rename(output)
    return manifest
