"""The installed demo produces an investigated alert that can be shared and replayed."""

import json
from pathlib import Path
from zipfile import ZipFile

from typer.testing import CliRunner

from siops.cli import app
from siops.triage import TriageRun


def test_demo_shares_a_verified_replay(tmp_path: Path) -> None:
    runner = CliRunner()
    output = tmp_path / "demo"
    result = runner.invoke(app, ["demo", str(output)])
    assert result.exit_code == 0, result.output

    (entry,) = TriageRun.model_validate_json(
        (output / "triage" / "triage.json").read_bytes()
    ).entries
    assert entry.investigation is not None and entry.status == "investigated"
    assert entry.alert.service.name == "checkout" and entry.alert.recovered_at
    assert entry.investigation.candidates[0].service.name == "inventory"
    report = (output / "report.html").read_text(encoding="utf-8")
    assert "Trace dependencies" in report and "Verified" in report
    assert 'name="trace-alert-0001" open><summary>inventory</summary>' in report
    assert 'href="#alert-0001-trace-1">checkout</a>' in report
    assert "All observed edges (1)" in report

    received = tmp_path / "received"
    with ZipFile(output / "incident.zip") as archive:
        assert {"report.html", "SHA256SUMS", "triage.json"} <= set(archive.namelist())
        assert all("evaluator" not in name for name in archive.namelist())
    unpack = runner.invoke(app, ["unpack", str(output / "incident.zip"), str(received)])
    assert unpack.exit_code == 0, unpack.output
    again = runner.invoke(app, ["unpack", str(output / "incident.zip"), str(received)])
    assert again.exit_code == 2
    check = runner.invoke(app, ["verify", str(received)])
    assert check.exit_code == 0, check.output
    verified = json.loads(check.stdout)
    assert verified["status"] == "verified"
    assert verified["verified_queries"] == verified["queries"] == 5

    replay = runner.invoke(
        app,
        [
            "agent",
            str(received / entry.incident_id / "bundle"),
            "--evidence-dir",
            str(tmp_path / "replayed"),
        ],
    )
    assert replay.exit_code == 0, replay.output
    assert (
        json.loads(replay.stdout)["candidates"]
        == entry.investigation.model_dump(mode="json")["candidates"]
    )

    repeated = runner.invoke(app, ["demo", str(output)])
    assert repeated.exit_code == 2
    assert (output / "report.html").read_text(encoding="utf-8") == report
