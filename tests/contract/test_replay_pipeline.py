"""Exercise incident detection, investigation and scoring with a generated fixture."""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from siops.cli import app


def _run(runner: CliRunner, *args: str | Path) -> str:
    result = runner.invoke(app, [str(arg) for arg in args])
    assert result.exit_code == 0, result.output
    return result.stdout


def _json(path: Path) -> Any:
    return json.loads(path.read_bytes())


def _verify_detection(
    runner: CliRunner, demo: Path, root: Path, evaluator: Path
) -> Path:
    # The existing demo provides the sustained fault. Add healthy and single-miss
    # probe streams to exercise the alert thresholds on the same monitor.
    probes = [
        json.loads(line)
        for line in (demo / "probes.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    monitor = {"name": "checkout"}
    exposure = {
        "monitor": monitor,
        "window": {"start": probes[0]["observed_at"], "end": probes[-1]["observed_at"]},
    }
    incident = {
        "id": "fixture-fault",
        "monitor": monitor,
        "culprits": [{"name": "inventory"}],
        "window": {"start": "2026-01-01T00:00:57Z", "end": "2026-01-01T00:01:33Z"},
    }

    variants = {"sustained": demo / "probes.jsonl"}
    for variant in ("healthy", "brief"):
        probe_path = root.parent / f"{variant}.jsonl"
        records = [
            probe | {"status": 503 if variant == "brief" and index == 19 else 204}
            for index, probe in enumerate(probes)
        ]
        probe_path.write_text(
            "".join(json.dumps(record) + "\n" for record in records), encoding="utf-8"
        )
        variants[variant] = probe_path

    root.mkdir()
    for threshold in (1, 2, 3):
        runs = []
        for variant, probe_path in variants.items():
            run_id = f"{variant}-{threshold}"
            _run(
                runner,
                "triage",
                probe_path,
                demo / "otlp",
                root / run_id,
                "--failures",
                str(threshold),
            )
            runs.append(
                {
                    "id": run_id,
                    "exposure": [exposure],
                    "incidents": [incident] if variant == "sustained" else [],
                }
            )
        labels = evaluator / f"detection-{threshold}.json"
        labels.write_text(json.dumps({"runs": runs}), encoding="utf-8")
        result = json.loads(_run(runner, "benchmark", "score-triage", root, labels))
        assert (result["detected"], result["missed"], result["duplicate_alerts"]) == (
            1,
            0,
            0,
        )
        assert result["false_alerts"] == int(threshold == 1)
        assert result["median_delay_seconds"] == 3 * (threshold - 1)
        assert result["correct_top1"] == 1 and result["top1"] == 1
    return root / "sustained-2"


def _verify_replay(runner: CliRunner, demo: Path, sustained: Path, root: Path) -> Path:
    archive = root / "incident.zip"
    _run(runner, "export", sustained, archive)
    received = root / "received"
    _run(runner, "unpack", archive, received)
    evidence = json.loads(_run(runner, "verify", received))
    assert (evidence["status"], evidence["verified_queries"]) == ("verified", 5)
    replay = json.loads(
        _run(runner, "replay", received, "alert-0001", root / "replayed")
    )
    assert replay["status"] == "matched"
    assert replay["investigation"]["candidates"][0]["service"]["name"] == "inventory"

    bundle_replay = root / "bundle-replay"
    _run(
        runner,
        "triage",
        demo / "probes.jsonl",
        received / "alert-0001/bundle",
        bundle_replay,
        "--bundle-input",
    )
    (bundle_alert,) = _json(bundle_replay / "triage.json")["entries"]
    assert bundle_alert["status"] == "investigated"
    assert (
        bundle_alert["investigation"]["candidates"][0]["service"]["name"] == "inventory"
    )
    return received


def _ranking_ledger(runner: CliRunner, prepared: Path, run: Path) -> Any:
    _run(
        runner,
        "benchmark",
        "predict",
        prepared / "benchmark.json",
        prepared / "bundles",
        run,
    )
    verification = json.loads(_run(runner, "benchmark", "verify", run))
    assert verification["status"] == "verified"
    assert verification["agent_predictions"] == 10
    assert verification["verified_queries"] == verification["queries"] == 42

    # Compare the prediction rows and their evidence independently of runtime timing.
    ledger = _json(run / "predictions.json")
    for prediction in ledger["predictions"]:
        prediction.pop("elapsed_seconds")
        report = prediction["report"]
        end = datetime.fromisoformat(report["incident"]["end"])
        for call in report["calls"]:
            assert datetime.fromisoformat(call["window"]["end"]) <= end
            call.pop("elapsed_seconds")
    return ledger


def test_generated_replay_scores_detection_and_rankings(tmp_path: Path) -> None:
    runner = CliRunner()
    demo = tmp_path / "demo"
    _run(runner, "demo", demo)
    evaluator = tmp_path / "evaluator"
    evaluator.mkdir()
    sustained = _verify_detection(runner, demo, tmp_path / "detection", evaluator)
    received = _verify_replay(runner, demo, sustained, tmp_path)

    prepared = tmp_path / "benchmark-input"
    _run(runner, "benchmark", "prepare-triage", prepared, received)
    (prepared / "evaluator").rename(evaluator / "case-map")
    spec = prepared / "benchmark.json"
    manifest = _json(spec)
    manifest["conditions"].extend(
        [
            {"name": "hidden", "mask_percent": 100, "seeds": [11, 22]},
            {"name": "single-query", "queries": 1},
        ]
    )
    spec.write_text(json.dumps(manifest), encoding="utf-8")
    initial, repeat = tmp_path / "initial", tmp_path / "repeat"
    assert _ranking_ledger(runner, prepared, initial) == _ranking_ledger(
        runner, prepared, repeat
    )

    (case,) = manifest["cases"]
    labels = evaluator / "ranking.json"
    labels.write_text(
        json.dumps(
            {"cases": [{"id": case["id"], "services": [{"name": "inventory"}]}]}
        ),
        encoding="utf-8",
    )
    scores = _run(runner, "benchmark", "score", initial / "predictions.json", labels)
    summaries = {
        (row["condition"], row["arm"]): row for row in json.loads(scores)["summaries"]
    }
    for arm in ("fixed", "adaptive"):
        full = summaries["full", arm]
        assert (full["observations"], full["top1"], full["queries"]) == (1, 1, 5)
        hidden = summaries["hidden", arm]
        assert (
            hidden["observations"],
            hidden["coverage"],
            hidden["operational_top1"],
        ) == (2, 0, 0)
        assert (
            hidden["cost"]["unavailable"] == 10 and hidden["selective_accuracy"] is None
        )
        masked = summaries["mask30", arm]
        assert masked["queries"] == 5 and masked["cost"]["unavailable"] > 0
        capped = summaries["single-query", arm]
        assert (
            capped["observations"],
            capped["queries"],
            capped["operational_top1"],
        ) == (
            1,
            1,
            0,
        )

    score_file = tmp_path / "scores.json"
    score_file.write_text(scores, encoding="utf-8")
    html = tmp_path / "benchmark.html"
    _run(runner, "benchmark", "report", score_file, html)
    assert 'id="condition-hidden"' in html.read_text(encoding="utf-8")
