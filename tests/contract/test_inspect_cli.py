import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from rich.text import Text
from typer.testing import CliRunner

from siops.cli import app
from siops.telemetry import Incident, LogRecord, ServiceId, Signal
from siops.telemetry.bundle import write_incident_bundle
from siops.telemetry.missing import MaskMode, sample_missing_cells

START = datetime(2027, 1, 4, 10, tzinfo=UTC)
END = START + timedelta(minutes=20)
INVENTORY = (ServiceId(name="frontend", namespace="shop"), ServiceId(name="backend"))


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    evaluator = tmp_path / "evaluator"
    evaluator.mkdir()
    (evaluator / "labels.json").write_text('{"ground_truth": "EVALUATOR-ONLY"}')
    return write_incident_bundle(
        tmp_path / "ob-test",
        incident=Incident(
            incident_id="ob-test",
            source="fixture",
            observation_start=START,
            observation_end=END,
            available_signals=(Signal.METRICS, Signal.LOGS),
        ),
        services=INVENTORY,
        metrics=[],
        logs=[
            LogRecord(
                service=INVENTORY[0],
                timestamp=START,
                source="fixture",
                body="RAW-LOG-BODY",
            )
        ],
    )


def test_inspect_reports_public_metadata_and_reproducible_mask_counts(
    bundle: Path,
) -> None:
    runner = CliRunner()
    result = runner.invoke(app, ["inspect", str(bundle), "--seed", "4101"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["incident"]["observation_start"] == "2027-01-04T10:00:00Z"
    assert data["incident"]["observation_end"] == "2027-01-04T10:20:00Z"
    assert data["services"] == [service.model_dump() for service in INVENTORY]
    assert data["telemetry"] == {
        "metrics": {"status": "empty", "stored_rows": 0},
        "logs": {"status": "ok", "stored_rows": 1},
        "traces": {"status": "unavailable", "stored_rows": None},
    }
    mask = data["mask"]
    assert mask["seed"] == 4101 and mask["target_percent"] == 30
    assert mask["total_cells"] == 6 and mask["masked_cells"] == 1
    assert sum(mask["masked_by_modality"].values()) == 1
    assert (
        runner.invoke(app, ["inspect", str(bundle), "--seed", "4101"]).stdout
        == result.stdout
    )
    assert (
        json.loads(runner.invoke(app, ["inspect", str(bundle)]).stdout)["mask"] is None
    )
    assert not any(
        secret in result.output
        for secret in ("EVALUATOR-ONLY", "ground_truth", "RAW-LOG-BODY", str(bundle))
    )


def test_inspect_rejects_evaluator_directory_and_redacts_invalid_manifest(
    bundle: Path,
) -> None:
    runner = CliRunner()
    direct = runner.invoke(app, ["inspect", str(bundle.parent / "evaluator")])
    assert direct.exit_code == 1
    assert "valid public manifest" in direct.stderr
    assert "EVALUATOR-ONLY" not in direct.output

    manifest = bundle / "manifest.json"
    data = json.loads(manifest.read_text())
    data["ground_truth"] = "EVALUATOR-ONLY"
    manifest.write_text(json.dumps(data))
    invalid = runner.invoke(app, ["inspect", str(bundle)])
    assert invalid.exit_code == 1
    assert "valid public manifest" in invalid.stderr
    assert (
        "ground_truth" not in invalid.output and "EVALUATOR-ONLY" not in invalid.output
    )


def test_mask_percent_requires_seed_and_accepts_zero(bundle: Path) -> None:
    runner = CliRunner()
    invalid = runner.invoke(app, ["inspect", str(bundle), "--mask-percent", "0"])
    assert invalid.exit_code == 2
    assert "--mask-percent requires --seed" in Text.from_ansi(invalid.output).plain
    result = runner.invoke(
        app, ["inspect", str(bundle), "--seed", "4101", "--mask-percent", "0"]
    )
    assert result.exit_code == 0
    assert json.loads(result.stdout)["mask"]["masked_cells"] == 0


def test_clustered_mask_is_shared_by_inspect_and_agent(bundle: Path) -> None:
    runner = CliRunner()
    options = ["--mask-percent", "50", "--mask-mode", "service-clustered"]
    seed = 4101
    missing = set(
        sample_missing_cells(
            INVENTORY,
            incident_id="ob-test",
            seed=seed,
            percent=50,
            mode=MaskMode.SERVICE_CLUSTERED,
        )
    )
    inspection = runner.invoke(
        app, ["inspect", str(bundle), "--seed", str(seed), *options]
    )
    assert inspection.exit_code == 0, inspection.output
    meta = json.loads(inspection.stdout)["mask"]
    assert meta["mode"] == "service-clustered"
    assert meta["masked_cells"] == 3 and meta["fully_masked_services"] == 1
    assert meta["masked_by_modality"] == {signal.value: 1 for signal in Signal}
    assert "EVALUATOR-ONLY" not in inspection.stdout
    result = runner.invoke(
        app,
        [
            "agent",
            str(bundle),
            "--evidence-dir",
            str(bundle.parent / "evidence"),
            "--mask-seed",
            str(seed),
            "--queries",
            "4",
            *options,
        ],
    )
    assert result.exit_code == 0, result.output
    calls = json.loads(result.stdout)["calls"]
    assert len(calls) == 4
    for call in calls:
        cell = ServiceId.model_validate(call["service"]), Signal(call["signal"])
        assert (call["status"] == "unavailable") == (cell in missing)


def test_inspect_real_re2_ob_does_not_expose_evaluator_fields() -> None:
    root = os.environ.get("SIOPS_RE2_OB_BUNDLES")
    labels = os.environ.get("SIOPS_RE2_OB_LABELS")
    if not (root and labels):
        pytest.skip(
            "set SIOPS_RE2_OB_BUNDLES and SIOPS_RE2_OB_LABELS for a real bundle"
        )
    truth = next(
        row for row in json.loads(Path(labels).read_text()) if row["id"] == "ob-001"
    )
    result = CliRunner().invoke(
        app, ["inspect", str(Path(root) / "ob-001"), "--seed", "4101"]
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert set(data) == {
        "incident",
        "service_inventory_status",
        "services",
        "telemetry",
        "mask",
    }
    assert set(data["incident"]) == {
        "incident_id",
        "observation_start",
        "observation_end",
        "available_signals",
        "source",
        "schema_version",
    }
    assert data["incident"]["incident_id"] == "ob-001"
    assert data["telemetry"]["traces"]["stored_rows"] > 0
    assert data["mask"]["total_cells"] == 3 * len(data["services"])
    assert data["mask"]["masked_cells"] == 30 * data["mask"]["total_cells"] // 100
    assert (
        truth["source"] not in result.output and str(Path(labels)) not in result.output
    )
    assert '"ground_truth"' not in result.output and '"fault"' not in result.output
