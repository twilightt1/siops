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
