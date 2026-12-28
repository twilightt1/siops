"""Package a saved triage snapshot for offline verification and replay."""

from hashlib import file_digest
from os import link
from pathlib import Path
from re import fullmatch
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from siops.report import render_triage_report
from siops.triage import TriageEntry
from siops.triage_bundle import copy_alert_bundle, copy_local_file
from siops.verification import read_triage_run, verify_triage_evidence


def _copy_incident(run_dir: Path, snapshot: Path, entry: TriageEntry) -> None:
    report = entry.investigation
    if report is None:
        return
    case = run_dir / entry.incident_id
    evidence = case / "evidence"
    if evidence.is_symlink():
        raise ValueError(f"expected a local evidence directory: {entry.incident_id}")
    copy_alert_bundle(run_dir, snapshot / entry.incident_id / "bundle", entry)

    saved_evidence = snapshot / entry.incident_id / "evidence"
    saved_evidence.mkdir()
    refs = {call.evidence.artifact_id for call in report.calls if call.evidence}
    for artifact_id in sorted(refs):
        if fullmatch(r"[a-f0-9]{64}", artifact_id) is None:
            raise ValueError(f"invalid evidence reference: {entry.incident_id}")
        name = f"{artifact_id}.json"
        copy_local_file(evidence / name, saved_evidence / name)


def export_triage_run(run_dir: Path, output: Path) -> Path:
    """Create a new ZIP with report, replay bundles and verified query evidence."""
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    with TemporaryDirectory(dir=output.parent, prefix=".siops-export-") as temporary:
        staging = Path(temporary)
        snapshot = staging / "snapshot"
        snapshot.mkdir()
        copy_local_file(run_dir / "triage.json", snapshot / "triage.json")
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
