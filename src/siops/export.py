"""Package a saved triage snapshot for offline verification and replay."""

from hashlib import file_digest
from os import link
from pathlib import Path
from re import fullmatch
from shutil import copyfile
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from siops.report import render_triage_report
from siops.telemetry import Incident
from siops.triage import TriageEntry
from siops.verification import read_triage_run, verify_triage_evidence


def _copy_file(source: Path, destination: Path) -> None:
    if source.is_symlink() or not source.is_file():
        raise ValueError(f"expected a local file: {source.name}")
    copyfile(source, destination)


def _copy_incident(run_dir: Path, snapshot: Path, entry: TriageEntry) -> None:
    report = entry.investigation
    if report is None:
        return
    case = run_dir / entry.incident_id
    bundle = case / "bundle"
    evidence = case / "evidence"
    if case.is_symlink() or bundle.is_symlink() or evidence.is_symlink():
        raise ValueError(f"expected a local incident directory: {entry.incident_id}")
    saved_bundle = snapshot / entry.incident_id / "bundle"
    saved_bundle.mkdir(parents=True)
    manifest = saved_bundle / "manifest.json"
    _copy_file(bundle / manifest.name, manifest)
    incident = Incident.model_validate_json(manifest.read_bytes())
    if (
        incident.incident_id != entry.incident_id
        or incident.observation_start != entry.window.start
        or incident.observation_end != entry.window.end
    ):
        raise ValueError(f"bundle does not match the alert window: {entry.incident_id}")
    _copy_file(bundle / "services.parquet", saved_bundle / "services.parquet")
    for signal in incident.available_signals:
        name = f"{signal.value}.parquet"
        _copy_file(bundle / name, saved_bundle / name)

    saved_evidence = snapshot / entry.incident_id / "evidence"
    saved_evidence.mkdir()
    refs = {call.evidence.artifact_id for call in report.calls if call.evidence}
    for artifact_id in sorted(refs):
        if fullmatch(r"[a-f0-9]{64}", artifact_id) is None:
            raise ValueError(f"invalid evidence reference: {entry.incident_id}")
        name = f"{artifact_id}.json"
        _copy_file(evidence / name, saved_evidence / name)


def export_triage_run(run_dir: Path, output: Path) -> Path:
    """Create a new ZIP with report, replay bundles and verified query evidence."""
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    with TemporaryDirectory(dir=output.parent, prefix=".siops-export-") as temporary:
        staging = Path(temporary)
        snapshot = staging / "snapshot"
        snapshot.mkdir()
        _copy_file(run_dir / "triage.json", snapshot / "triage.json")
        for entry in read_triage_run(snapshot).entries:
            _copy_incident(run_dir, snapshot, entry)

        verification = verify_triage_evidence(snapshot)
        if verification.issues:
            first = verification.issues[0]
            raise ValueError(
                f"evidence verification failed for {first.incident_id}: {first.reason}"
            )
        render_triage_report(snapshot, snapshot / "report.html")

        archive = staging / "run.zip"
        checksums = []
        with ZipFile(archive, "x", compression=ZIP_DEFLATED) as zipped:
            for path in sorted(snapshot.rglob("*")):
                if path.is_file():
                    name = path.relative_to(snapshot).as_posix()
                    with path.open("rb") as stream:
                        checksums.append(
                            f"{file_digest(stream, 'sha256').hexdigest()}  {name}\n"
                        )
                    zipped.write(path, name)
            zipped.writestr("SHA256SUMS", "".join(checksums))
        link(archive, output)
    return output
