"""Verify and unpack a SIOps incident archive to a new replay directory."""

from hashlib import sha256
from pathlib import Path
from re import fullmatch
from stat import S_IFMT, S_IFREG
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from siops.triage_bundle import (
    bundle_data_files,
    evidence_filenames,
    read_alert_manifest,
)
from siops.verification import read_triage_run, verify_triage_evidence

DEFAULT_MAX_UNPACK_BYTES = 1024**3


def _read_checksums(archive: ZipFile) -> tuple[bytes, dict[str, str]]:
    members = archive.infolist()
    names = {member.filename for member in members}
    if len(names) != len(members):
        raise ValueError("archive contains duplicate file names")
    if any(
        member.is_dir()
        or member.flag_bits & 1
        or (
            member.create_system == 3
            and S_IFMT(member.external_attr >> 16) not in (0, S_IFREG)
        )
        for member in members
    ):
        raise ValueError("archive must contain only regular, unencrypted files")
    if "SHA256SUMS" not in names:
        raise ValueError("archive is missing SHA256SUMS")
    names.remove("SHA256SUMS")

    # The export format uses 64 digest characters, two spaces, and one newline per file.
    expected_size = sum(64 + 2 + len(name.encode("utf-8")) + 1 for name in names)
    if archive.getinfo("SHA256SUMS").file_size != expected_size:
        raise ValueError("SHA256SUMS does not match the archive file list")
    raw = archive.read("SHA256SUMS")
    checksums: dict[str, str] = {}
    for line in raw.decode("utf-8").splitlines():
        digest, _, name = line.partition("  ")
        if (
            fullmatch(r"[a-f0-9]{64}", digest) is None
            or name not in names
            or name in checksums
        ):
            raise ValueError("SHA256SUMS contains an invalid entry")
        checksums[name] = digest
    if checksums.keys() != names:
        raise ValueError("SHA256SUMS does not cover exactly the archive files")
    return raw, checksums


def _check_size(archive: ZipFile, max_bytes: int) -> None:
    total_bytes = sum(member.file_size for member in archive.infolist())
    if total_bytes > max_bytes:
        raise ValueError(
            f"archive exceeds unpack limit of {max_bytes:,} expanded bytes"
        )


def _unpack(archive: ZipFile, staging: Path) -> None:
    raw_checksums, checksums = _read_checksums(archive)

    def copy(relative: str) -> Path:
        # Only paths derived from the validated triage and bundle models are written.
        expected = checksums.pop(relative, None)
        if expected is None:
            raise ValueError(f"archive is missing {relative}")
        output = staging / relative
        output.parent.mkdir(parents=True, exist_ok=True)
        digest = sha256()
        with archive.open(relative) as source, output.open("xb") as destination:
            while block := source.read(1024 * 1024):
                digest.update(block)
                destination.write(block)
        if digest.hexdigest() != expected:
            raise ValueError(f"checksum mismatch for {relative}")
        return output

    copy("triage.json")
    copy("report.html")
    if "content-stripped.json" in checksums:
        copy("content-stripped.json")
    run = read_triage_run(staging)
    for entry in run.entries:
        if entry.investigation is None:
            continue
        bundle_dir = f"{entry.incident_id}/bundle"
        incident = read_alert_manifest(copy(f"{bundle_dir}/manifest.json"), entry)
        for name in bundle_data_files(incident):
            copy(f"{bundle_dir}/{name}")
        evidence_dir = staging / entry.incident_id / "evidence"
        evidence_dir.mkdir()
        for name in evidence_filenames(entry):
            copy(f"{entry.incident_id}/evidence/{name}")
    if checksums:
        raise ValueError("archive contains files outside the triage snapshot")

    verification = verify_triage_evidence(staging)
    if verification.issues:
        first = verification.issues[0]
        raise ValueError(
            f"evidence verification failed for {first.incident_id}: {first.reason}"
        )
    (staging / "SHA256SUMS").write_bytes(raw_checksums)


def unpack_triage_run(
    source: Path, output: Path, *, max_bytes: int = DEFAULT_MAX_UNPACK_BYTES
) -> Path:
    """Verify and publish a snapshot within the expanded archive byte budget."""
    if max_bytes < 1:
        raise ValueError("the unpack limit must be a positive number of bytes")
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    with TemporaryDirectory(dir=output.parent, prefix=".siops-unpack-") as temporary:
        staging = Path(temporary) / "snapshot"
        staging.mkdir()
        try:
            with ZipFile(source) as archive:
                _check_size(archive, max_bytes)
                _unpack(archive, staging)
        except (
            BadZipFile,
            CompressionError,
            NotImplementedError,
            UnicodeError,
        ) as error:
            raise ValueError("expected a valid SIOps incident ZIP") from error
        if output.exists() or output.is_symlink():
            raise FileExistsError(output)
        staging.rename(output)
    return output
