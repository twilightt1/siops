"""End-to-end scoring includes misses, duplicate alerts and abstentions."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from siops.benchmark_detection import TriageLabels, score_triage_runs
from siops.cli import app

START = datetime(2026, 1, 1, tzinfo=UTC)
PROBE = {"name": "frontend", "namespace": "shop"}
OTHER_PROBE = {"name": "frontend", "namespace": "other"}
CAUSE = {"name": "inventory", "namespace": "shop"}


def _at(seconds: int) -> str:
    return (START + timedelta(seconds=seconds)).isoformat()


def _window(start: int, end: int) -> dict[str, str]:
    return {"start": _at(start), "end": _at(end)}


def _incident(name: str, start: int, end: int) -> dict[str, Any]:
    return {
        "id": name,
        "monitor": PROBE,
        "window": _window(start, end),
        "culprits": [CAUSE],
    }


def _alert(
    number: int,
    timestamp: int,
    *,
    monitor: dict[str, str] = PROBE,
    candidates: tuple[dict[str, str], ...] = (),
    abstained: bool = False,
) -> dict[str, Any]:
    return {
        "incident_id": f"alert-{number:04d}",
        "alert": {
            "service": monitor,
            "detected_at": _at(timestamp),
            "first_failure_at": _at(timestamp - 1),
        },
        "window": _window(timestamp - 1, timestamp + 2),
        "status": "investigated" if candidates else "waiting_for_window",
        "investigation": {
            "policy": "fixed",
            "stop_reason": "cells_exhausted",
            "abstained": abstained,
            "candidates": [
                {"service": service, "score": 3 - i, "evidence": []}
                for i, service in enumerate(candidates)
            ],
            "calls": [],
        }
        if candidates
        else None,
    }


def _run(root: Path, ident: str, entries: list[dict[str, Any]]) -> None:
    destination = root / ident
    destination.mkdir()
    (destination / "triage.json").write_text(
        json.dumps(
            {
                "failures": 2,
                "recoveries": 2,
                "max_gap_seconds": 10,
                "window_seconds": 30,
                "max_queries": 5,
                "timeout_seconds": 30,
                "entries": entries,
            }
        )
    )


def test_score_triage_cli_separates_detection_from_operational_ranking(
    tmp_path: Path,
) -> None:
    other_inventory = CAUSE | {"namespace": "other"}
    _run(
        tmp_path,
        "episode",
        [
            _alert(1, 11, candidates=(other_inventory, CAUSE)),
            _alert(2, 14, candidates=(CAUSE,)),
            _alert(3, 18, monitor=OTHER_PROBE),
            _alert(4, 22, candidates=(CAUSE,), abstained=True),
            _alert(5, 40),
            _alert(6, 60),
            _alert(7, 100),
        ],
    )
    _run(tmp_path, "healthy", [])
    exposures = [
        {"monitor": monitor, "window": _window(0, 100)}
        for monitor in (PROBE, OTHER_PROBE)
    ]
    labels: dict[str, Any] = {
        "runs": [
            {
                "id": "episode",
                "exposure": exposures,
                "incidents": [
                    _incident("rank-two", 10, 20),
                    _incident("abstain", 20, 30),
                    _incident("pending", 40, 45),
                    _incident("missed", 50, 60),
                ],
            },
            {"id": "healthy", "exposure": exposures[:1]},
        ],
    }
    label_file = tmp_path / "labels.json"
    label_file.write_text(json.dumps(labels))
    result = CliRunner().invoke(
        app, ["benchmark", "score-triage", str(tmp_path), str(label_file)]
    )
    assert result.exit_code == 0, result.output
    score = json.loads(result.stdout)
    assert (
        score["detected"],
        score["missed"],
        score["false_alerts"],
        score["duplicate_alerts"],
    ) == (3, 1, 4, 1)
    assert score["detection_precision"] == pytest.approx(3 / 7)
    assert score["detection_recall"] == 0.75
    assert score["detection_f1"] == pytest.approx(6 / 11)
    assert score["median_delay_seconds"] == 1
    assert score["negative_exposure_hours"] == pytest.approx(265 / 3600)
    assert score["false_alerts_per_negative_hour"] == pytest.approx(3 / (265 / 3600))
    assert (score["answered"], score["correct_top1"], score["top1"], score["mrr"]) == (
        1,
        0,
        0,
        0.125,
    )
    assert [row["rank"] for row in score["runs"][0]["incidents"]] == [
        2,
        None,
        None,
        None,
    ]
    assert score["runs"][0]["incidents"][2]["status"] == "waiting_for_window"
    assert score["runs"][0]["negative_alerts"] == [
        "alert-0003",
        "alert-0006",
        "alert-0007",
    ]
    assert score["runs"][0]["duplicate_alerts"] == ["alert-0002"]

    labels["runs"][0]["incidents"].append(_incident("overlap", 15, 22))
    label_file.write_text(json.dumps(labels))
    overlap = CliRunner().invoke(
        app, ["benchmark", "score-triage", str(tmp_path), str(label_file)]
    )
    assert overlap.exit_code == 1 and "must not overlap" in overlap.stderr


def test_score_triage_with_no_incidents_and_no_alerts(tmp_path: Path) -> None:
    _run(tmp_path, "healthy", [])
    labels = TriageLabels.model_validate(
        {
            "runs": [
                {
                    "id": "healthy",
                    "exposure": [{"monitor": PROBE, "window": _window(0, 40)}],
                }
            ]
        }
    )
    with pytest.raises(ValueError, match="run IDs"):
        score_triage_runs({}, labels)
    label_file = tmp_path / "labels.json"
    label_file.write_text(labels.model_dump_json())
    command = ["benchmark", "score-triage", str(tmp_path), str(label_file)]
    result = CliRunner().invoke(app, command)
    assert result.exit_code == 0, result.output
    score = json.loads(result.stdout)
    assert score["top1"] is None and score["detection_f1"] is None
    assert score["false_alerts_per_negative_hour"] == 0
