"""Copy the replay inputs of an investigated alert."""

from collections.abc import Iterable
from pathlib import Path
from re import fullmatch
from shutil import copyfile

from siops.telemetry import Incident
from siops.triage import TriageEntry


def copy_local_file(source: Path, destination: Path) -> None:
    if source.is_symlink() or not source.is_file():
        raise ValueError(f"expected a local file: {source.name}")
    copyfile(source, destination)


def bundle_data_files(incident: Incident) -> Iterable[str]:
    yield "services.parquet"
    for signal in incident.available_signals:
        yield f"{signal.value}.parquet"


def read_alert_manifest(manifest: Path, entry: TriageEntry) -> Incident:
    incident = Incident.model_validate_json(manifest.read_bytes())
    if (
        incident.incident_id != entry.incident_id
        or incident.observation_start != entry.window.start
        or incident.observation_end != entry.window.end
    ):
        raise ValueError(f"bundle does not match the alert window: {entry.incident_id}")
    return incident


def evidence_filenames(entry: TriageEntry) -> Iterable[str]:
    if entry.investigation is None:
        return
    refs = {
        call.evidence.artifact_id for call in entry.investigation.calls if call.evidence
    }
    for artifact_id in sorted(refs):
        if fullmatch(r"[a-f0-9]{64}", artifact_id) is None:
            raise ValueError(f"invalid evidence reference: {entry.incident_id}")
        yield f"{artifact_id}.json"


def copy_alert_bundle(
    run_dir: Path, destination: Path, entry: TriageEntry, *, strip_content: bool = False
) -> Incident:
    """Copy the declared bundle files for an entry returned by read_triage_run."""
    case = run_dir / entry.incident_id
    bundle = case / "bundle"
    if case.is_symlink() or bundle.is_symlink():
        raise ValueError(f"expected a local incident directory: {entry.incident_id}")
    destination.mkdir(parents=True)
    manifest = destination / "manifest.json"
    copy_local_file(bundle / manifest.name, manifest)
    incident = read_alert_manifest(manifest, entry)
    if strip_content:
        incident = incident.model_copy(update={"content_profile": "strip-content"})
        manifest.write_text(incident.model_dump_json(indent=2) + "\n", encoding="utf-8")
        from siops.telemetry.bundle import (
            copy_inventory_without_metadata,
            copy_signal_without_content,
        )

        copy_inventory_without_metadata(
            bundle / "services.parquet", destination / "services.parquet"
        )
        for signal in incident.available_signals:
            name = f"{signal.value}.parquet"
            copy_signal_without_content(bundle / name, destination / name, signal)
    else:
        for name in bundle_data_files(incident):
            copy_local_file(bundle / name, destination / name)
    return incident
