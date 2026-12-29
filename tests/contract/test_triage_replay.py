"""Saved deterministic settings survive export and reproduce query evidence."""

import json
from pathlib import Path
from zipfile import ZipFile

from typer.testing import CliRunner

from siops.cli import app
from siops.demo import create_demo
from siops.triage import TriageRun


def test_replay_uses_exported_settings_and_reports_differences(tmp_path: Path) -> None:
    runner = CliRunner()
    demo = tmp_path / "demo"
    create_demo(demo)
    run = tmp_path / "original"
    triage = runner.invoke(
        app,
        [
            "triage",
            str(demo / "probes.jsonl"),
            str(demo / "otlp"),
            str(run),
            "--queries",
            "4",
            "--policy",
            "adaptive",
            "--prioritize-service",
            "inventory",
            "--explore-services",
            "1",
            "--preserve-metric-attributes",
            "--log-contains",
            "timed out",
            "--min-score-margin",
            "0.1",
        ],
    )
    assert triage.exit_code == 0, triage.output
    (saved,) = TriageRun.model_validate_json(triage.stdout).entries
    assert saved.replay_settings is not None
    assert saved.replay_settings.preserve_metric_attributes
    assert saved.replay_settings.priorities[0].name == "inventory"

    archive = tmp_path / "export.zip"
    exported = runner.invoke(app, ["export", str(run), str(archive)])
    assert exported.exit_code == 0, exported.output
    received = tmp_path / "received"
    with ZipFile(archive) as bundle:
        bundle.extractall(received)

    def replay(evidence: Path) -> tuple[int, str]:
        result = runner.invoke(
            app, ["replay", str(received), saved.incident_id, str(evidence)]
        )
        return result.exit_code, result.output

    code, text = replay(tmp_path / "matched")
    assert code == 0, text
    output = json.loads(text)
    assert output["status"] == "matched" and output["differences"] == []
    report = output["investigation"]
    assert len(report["calls"]) == 4
    assert report["calls"][0]["service"]["name"] == "inventory"
    assert report["log_contains"] == "timed out"

    inside = received / "would-modify-input"
    code, text = replay(inside)
    assert code == 2 and not inside.exists()

    summary = received / "triage.json"
    recorded = json.loads(summary.read_bytes())
    recorded["entries"][0]["investigation"]["candidates"][0]["score"] += 1
    summary.write_text(json.dumps(recorded), encoding="utf-8")
    code, text = replay(tmp_path / "different")
    assert code == 1, text
    assert json.loads(text)["differences"] == ["candidates"]

    del recorded["entries"][0]["replay_settings"]
    summary.write_text(json.dumps(recorded), encoding="utf-8")
    legacy = tmp_path / "legacy"
    code, text = replay(legacy)
    assert code == 2 and "original replay settings are unavailable" in text
    assert not legacy.exists()
