"""The receiver checks the archive before publishing a replay directory."""

from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

from typer.testing import CliRunner

from siops.cli import app
from siops.demo import create_demo


def test_unpack_rejects_a_damaged_or_incomplete_export(tmp_path: Path) -> None:
    demo = tmp_path / "demo"
    create_demo(demo)
    with ZipFile(demo / "incident.zip") as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    bundle_file = "alert-0001/bundle/metrics.parquet"
    evidence_file = next(name for name in files if "/evidence/" in name)

    damaged = files | {bundle_file: files[bundle_file] + b"partial transfer"}
    incomplete = {
        name: contents for name, contents in files.items() if name != bundle_file
    }
    invalid_evidence = files | {evidence_file: files[evidence_file] + b" "}
    old_digest = sha256(files[evidence_file]).hexdigest().encode()
    new_digest = sha256(invalid_evidence[evidence_file]).hexdigest().encode()
    invalid_evidence["SHA256SUMS"] = files["SHA256SUMS"].replace(
        old_digest + b"  ", new_digest + b"  "
    )

    runner = CliRunner()
    for name, inputs, message in (
        ("damaged", damaged, "checksum mismatch"),
        ("incomplete", incomplete, "SHA256SUMS does not match"),
        ("invalid-evidence", invalid_evidence, "evidence verification failed"),
    ):
        source = tmp_path / f"{name}.zip"
        with ZipFile(source, "w") as archive:
            for member, contents in inputs.items():
                archive.writestr(member, contents)
        received = tmp_path / name
        result = runner.invoke(app, ["unpack", str(source), str(received)])
        assert result.exit_code == 2, result.output
        assert message in result.output
        assert not received.exists()
    assert not list(tmp_path.glob(".siops-unpack-*"))


def test_unpack_enforces_an_expanded_byte_budget(tmp_path: Path) -> None:
    demo = tmp_path / "demo"
    create_demo(demo)
    archive = demo / "incident.zip"
    with ZipFile(archive) as zipped:
        expanded_bytes = sum(member.file_size for member in zipped.infolist())

    receiver = CliRunner()
    rejected = tmp_path / "rejected"
    over_limit = receiver.invoke(
        app,
        ["unpack", str(archive), str(rejected), "--max-bytes", str(expanded_bytes - 1)],
    )
    assert over_limit.exit_code == 2, over_limit.output
    assert "archive exceeds unpack limit" in over_limit.output
    assert not rejected.exists()
    assert not list(tmp_path.glob(".siops-unpack-*"))

    accepted = tmp_path / "accepted"
    at_limit = receiver.invoke(
        app, ["unpack", str(archive), str(accepted), "--max-bytes", str(expanded_bytes)]
    )
    assert at_limit.exit_code == 0, at_limit.output
    assert (accepted / "triage.json").is_file()
