"""Probe detection, ground-truth separation and replay of investigated alerts."""

import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from shutil import copytree
from zipfile import ZipFile

import pytest
from pydantic import JsonValue
from typer.testing import CliRunner

from siops.adapters.otlp import OTLPFileReader
from siops.agent.investigation import Investigator, Policy
from siops.alerts import ProbeOutcome, detect_alerts
from siops.cli import app
from siops.telemetry import (
    Incident,
    LogQuery,
    LogRecord,
    MetricPoint,
    MetricQuery,
    ServiceId,
    Signal,
    TimeWindow,
    TraceQuery,
    TraceSpan,
)
from siops.telemetry.bundle import write_incident_bundle
from siops.telemetry.replay import ReplayReader
from siops.triage import TriageRun, TriageSession, triage_probes
from siops.watch import WatchEvent, watch_probes

_BASE = datetime(2026, 1, 1, tzinfo=UTC)
_MONITOR = ServiceId(name="storefront")


def _probe(second: int, status: int | None, name: str = "storefront") -> ProbeOutcome:
    return ProbeOutcome(
        observed_at=_BASE + timedelta(seconds=second),
        status=status,
        service=ServiceId(name=name),
    )


def _nanos(seconds: int) -> str:
    return str((int(_BASE.timestamp()) + seconds) * 10**9)


def _write_signal(
    directory: Path,
    signal: str,
    resources: str,
    scopes: str,
    record_type: str,
    rows: list[dict[str, object]],
) -> None:
    resource = {
        "attributes": [{"key": "service.name", "value": {"stringValue": "cart"}}]
    }
    (directory / f"{signal}.jsonl").write_text(
        json.dumps({resources: [{"resource": resource, scopes: [{record_type: rows}]}]})
        + "\n",
        encoding="utf-8",
    )


def test_groups_probe_failures_across_transients_gaps_and_recovery() -> None:
    outcomes = [
        _probe(0, 200),
        _probe(1, 500),
        _probe(1, 502, "other"),
        _probe(2, 204),
        _probe(3, None),
        _probe(4, 500),
        _probe(5, 500),
        _probe(20, 200),
        _probe(21, 200),
        _probe(22, 500),
        _probe(35, 500),
    ]
    (alert,) = detect_alerts(outcomes)
    assert alert.service == _MONITOR
    assert alert.first_failure_at == _probe(3, None).observed_at
    assert alert.detected_at == _probe(4, None).observed_at
    assert alert.recovered_at == _probe(21, None).observed_at

    with pytest.raises(ValueError, match="must increase"):
        detect_alerts([_probe(1, 500), _probe(1, 500)])
    with pytest.raises(ValueError, match="must be ordered"):
        detect_alerts([_probe(2, 500), _probe(1, 500)])


@pytest.mark.parametrize("bundle_input", [False, True])
def test_triage_cli_captures_label_free_window_and_replays(
    tmp_path: Path, bundle_input: bool
) -> None:
    outcomes = [
        _probe(second, 500 if 5 <= second <= 9 else 204) for second in range(14)
    ]
    probes = tmp_path / "probes.jsonl"
    probes.write_text(
        "\n".join(sample.model_dump_json() for sample in outcomes), encoding="utf-8"
    )
    source = tmp_path / "collector"
    source.mkdir()
    (source / "truth.json").write_text('{"culprit":"PRIVATE_EVALUATOR"}')
    _write_signal(
        source,
        "metrics",
        "resourceMetrics",
        "scopeMetrics",
        "metrics",
        [
            {
                "name": "error_rate",
                "gauge": {
                    "dataPoints": [
                        {"timeUnixNano": _nanos(t), "asDouble": 0.9 if t >= 6 else 0.1}
                        for t in range(2, 12)
                    ]
                },
            }
        ],
    )
    if not bundle_input:
        original_metrics = source / "metrics.jsonl"
        original_metrics.rename(source / "metrics-2026-01-01T00-00-05.000-size.jsonl")
    _write_signal(
        source,
        "traces",
        "resourceSpans",
        "scopeSpans",
        "spans",
        [
            {
                "traceId": "a" * 32,
                "spanId": f"{end:016x}",
                "name": "operation",
                "startTimeUnixNano": _nanos(9),
                "endTimeUnixNano": _nanos(end),
            }
            for end in (10, 11)
        ],
    )
    destination = tmp_path / "triage"
    opts = ["--window-seconds", "4"]
    if bundle_input:
        timeline = tmp_path / "timeline"
        OTLPFileReader(
            source,
            incident_id="full-observation",
            window=TimeWindow(start=_BASE, end=_probe(13, 204).observed_at),
        ).export_bundle(timeline)
        source = timeline
        opts.append("--bundle-input")
    result = CliRunner().invoke(
        app, ["triage", str(probes), str(source), str(destination), *opts]
    )
    assert result.exit_code == 0, result.output
    assert "PRIVATE_EVALUATOR" not in result.output
    (entry,) = TriageRun.model_validate_json(result.stdout).entries
    assert entry.status == "investigated"
    assert entry.alert.detected_at == _probe(6, 500).observed_at
    assert entry.investigation is not None
    assert entry.investigation.candidates[0].service.name == "cart"
    case = destination / entry.incident_id
    assert not (case / "bundle" / "truth.json").exists()
    assert (
        len(
            ReplayReader.from_bundle(case / "bundle")
            .get_traces(TraceQuery(window=entry.window))
            .records
        )
        == 1
    )
    replay = CliRunner().invoke(
        app,
        [
            "agent",
            str(case / "bundle"),
            "--evidence-dir",
            str(tmp_path / "replay"),
            "--window-seconds",
            "4",
        ],
    )
    assert replay.exit_code == 0, replay.output
    prediction = json.loads(replay.stdout)
    assert (
        prediction["candidates"]
        == entry.investigation.model_dump(mode="json")["candidates"]
    )
    html = tmp_path / "report.html"
    applied = CliRunner().invoke(app, ["report", str(destination), str(html)])
    assert applied.exit_code == 0, applied.output
    text = html.read_text(encoding="utf-8")
    assert 'href="#alert-0001-call-1"' in text
    assert "Verified" in text
    assert "Trace dependencies" in text
    assert "PRIVATE_EVALUATOR" not in text

    verified = CliRunner().invoke(app, ["verify", str(destination)])
    assert verified.exit_code == 0, verified.output
    checked = json.loads(verified.stdout)
    assert checked["verified_queries"] == checked["queries"] == 3
    assert checked["issues"] == []

    (case / "bundle" / "truth.json").write_text('{"culprit":"PRIVATE_EVALUATOR"}')
    (case / "evidence" / "unreferenced.json").write_text("unreferenced")
    packed = tmp_path / "run.zip"
    exported = CliRunner().invoke(app, ["export", str(destination), str(packed)])
    assert exported.exit_code == 0, exported.output
    archive_bytes = packed.read_bytes()
    received = tmp_path / "received"
    with ZipFile(packed) as archive:
        names = archive.namelist()
        assert {Path(name).name for name in names}.isdisjoint(
            {"truth.json", "unreferenced.json"}
        )
        assert {"triage.json", "report.html", "SHA256SUMS"}.issubset(names)
        for line in archive.read("SHA256SUMS").decode().splitlines():
            fingerprint, path = line.split("  ", 1)
            assert sha256(archive.read(path)).hexdigest() == fingerprint
        archive.extractall(received)
    assert "Verified" in (received / "report.html").read_text()
    moved = CliRunner().invoke(app, ["verify", str(received)])
    assert moved.exit_code == 0, moved.output
    second = CliRunner().invoke(app, ["export", str(destination), str(packed)])
    assert second.exit_code != 0
    assert packed.read_bytes() == archive_bytes
    received_bundle = received / entry.incident_id / "bundle"
    received_replay = CliRunner().invoke(
        app,
        [
            "agent",
            str(received_bundle),
            "--evidence-dir",
            str(tmp_path / "received-replay"),
            "--window-seconds",
            "4",
        ],
    )
    assert received_replay.exit_code == 0, received_replay.output
    assert json.loads(received_replay.stdout)["candidates"] == prediction["candidates"]

    summary = destination / "triage.json"
    original = summary.read_text()
    modified = json.loads(original)
    calls = modified["entries"][0]["investigation"]["calls"]
    artifact_id = calls[0]["evidence"]["artifact_id"]
    calls[0]["evidence"] = calls[1]["evidence"]
    summary.write_text(json.dumps(modified))
    swapped = CliRunner().invoke(app, ["verify", str(destination)])
    assert swapped.exit_code == 1, swapped.output
    assert json.loads(swapped.stdout)["issues"][0]["reason"] == "ledger_mismatch"

    summary.write_text(original)
    artifact = case / "evidence" / f"{artifact_id}.json"
    artifact.write_text("{}")
    corrupt = CliRunner().invoke(app, ["verify", str(destination)])
    assert corrupt.exit_code == 1, corrupt.output
    assert json.loads(corrupt.stdout)["issues"][0]["reason"] == "invalid"
    rejected = tmp_path / "rejected.zip"
    failed_export = CliRunner().invoke(app, ["export", str(destination), str(rejected)])
    assert failed_export.exit_code != 0
    assert not rejected.exists()
    artifact.unlink()
    missing = CliRunner().invoke(app, ["verify", str(destination)])
    assert missing.exit_code == 1, missing.output
    assert json.loads(missing.stdout)["issues"][0]["reason"] == "missing"
    assert not artifact.exists()


def test_stripped_archive_removes_content_and_keeps_verifiable_replay(
    tmp_path: Path,
) -> None:
    cart = ServiceId(name="cart", namespace="shop")
    secret = "PRIVATE-ARCHIVE-CANARY"
    fields: dict[str, JsonValue] = {"example.secret": secret}
    window = TimeWindow(start=_BASE, end=_probe(13, 204).observed_at)
    bundle = write_incident_bundle(
        tmp_path / "recorded",
        incident=Incident(
            incident_id="recording",
            observation_start=window.start,
            observation_end=window.end,
            available_signals=tuple(Signal),
            source="fixture",
        ),
        services=(cart,),
        metrics=[
            MetricPoint(
                service=cart,
                source="fixture",
                attributes=fields,
                name="latency",
                value=2 if t < 6 else 25,
                timestamp=_probe(t, 204).observed_at,
            )
            for t in range(2, 10)
        ],
        logs=[
            LogRecord(
                service=cart,
                source="fixture",
                attributes=fields,
                timestamp=_probe(t, 204).observed_at,
                body=secret,
                severity_text=secret,
            )
            for t in range(6, 10)
        ],
        traces=[
            TraceSpan(
                service=cart,
                source="fixture",
                name=secret,
                trace_id="trace",
                span_id="child",
                parent_span_id="parent",
                start=_probe(7, 204).observed_at,
                end=_probe(8, 204).observed_at,
                attributes=fields | {"otel.status_code": "ERROR"},
            ),
        ],
    )
    run = tmp_path / "triaged"
    outcomes = [_probe(t, 500 if 5 <= t <= 9 else 204) for t in range(14)]
    (entry,) = triage_probes(
        outcomes,
        bundle,
        run,
        bundle_input=True,
        window=timedelta(seconds=4),
        investigator=Investigator(Policy.FIXED, log_contains=secret),
    ).entries
    before = entry.investigation
    assert before is not None and before.candidates
    original = {
        path.relative_to(run): path.read_bytes()
        for path in run.rglob("*")
        if path.is_file()
    }
    archive = tmp_path / "shared.zip"
    runner = CliRunner()
    made = runner.invoke(app, ["export", str(run), str(archive), "--strip-content"])
    assert made.exit_code == 0, made.output
    extracted = tmp_path / "shared"
    with ZipFile(archive) as zipped:
        for row in zipped.read("SHA256SUMS").decode().splitlines():
            digest, name = row.split("  ", 1)
            assert sha256(zipped.read(name)).hexdigest() == digest
    unpacked = runner.invoke(app, ["unpack", str(archive), str(extracted)])
    assert unpacked.exit_code == 0, unpacked.output
    verified = runner.invoke(app, ["verify", str(extracted)])
    assert verified.exit_code == 0, verified.output
    assert json.loads(verified.stdout)["verified_queries"] == 3
    assert "Content-stripped export" in (extracted / "report.html").read_text()
    assert (extracted / "content-stripped.json").is_file()
    for path in extracted.rglob("*.json"):
        assert secret not in path.read_text()

    (shared,) = TriageRun.model_validate_json(
        (extracted / "triage.json").read_bytes()
    ).entries
    assert shared.replay_settings is None
    after = shared.investigation
    assert after is not None and after.log_contains is None
    assert [item.score for item in after.candidates] == [
        item.score for item in before.candidates
    ]
    assert all(
        call.evidence != prev.evidence
        for call, prev in zip(after.calls, before.calls, strict=True)
    )
    assert {ref for candidate in after.candidates for ref in candidate.evidence} <= {
        call.evidence for call in after.calls
    }
    replay_bundle = extracted / shared.incident_id / "bundle"
    reader = ReplayReader.from_bundle(replay_bundle)
    assert reader.get_services().records == (cart,)
    assert all(
        not sample.attributes
        for sample in reader.query_metrics(MetricQuery(window=shared.window)).records
    )
    logs = reader.search_logs(LogQuery(window=shared.window)).records
    assert len(logs) == 4 and all(
        log.body == "" and log.severity_text is None and not log.attributes
        for log in logs
    )
    (trace,) = reader.get_traces(TraceQuery(window=shared.window)).records
    assert trace.attributes == {"otel.status_code": "ERROR"}
    assert (trace.name, trace.trace_id, trace.parent_span_id) == (
        "operation",
        "trace",
        "parent",
    )

    repeated = tmp_path / "shared-again.zip"
    result = runner.invoke(app, ["export", str(extracted), str(repeated)])
    assert result.exit_code == 0, result.output
    with ZipFile(repeated) as zipped, ZipFile(archive) as first:
        assert zipped.read("content-stripped.json") == first.read(
            "content-stripped.json"
        )
        assert zipped.read("triage.json") == first.read("triage.json")
    assert all((run / path).read_bytes() == value for path, value in original.items())


@pytest.mark.parametrize("source_mode", ["triage", "bundle", "watch"])
def test_content_is_stripped_before_writing_bundle_and_query_artifacts(
    tmp_path: Path, source_mode: str
) -> None:
    collector = tmp_path / "collector"
    collector.mkdir()
    secret = "PRIVATE-INGEST-CANARY"
    attr = [{"key": "example.secret", "value": {"stringValue": secret}}]
    _write_signal(
        collector,
        "metrics",
        "resourceMetrics",
        "scopeMetrics",
        "metrics",
        [
            {
                "name": "latency",
                "gauge": {
                    "dataPoints": [
                        {
                            "timeUnixNano": _nanos(t),
                            "asDouble": 10 if t < 6 else 25,
                            "attributes": attr,
                        }
                        for t in range(2, 10)
                    ]
                },
            }
        ],
    )
    _write_signal(
        collector,
        "logs",
        "resourceLogs",
        "scopeLogs",
        "logRecords",
        [
            {
                "timeUnixNano": _nanos(t),
                "body": {"stringValue": secret},
                "severityText": secret,
                "attributes": attr,
            }
            for t in range(6, 10)
        ],
    )
    _write_signal(
        collector,
        "traces",
        "resourceSpans",
        "scopeSpans",
        "spans",
        [
            {
                "traceId": "a" * 32,
                "spanId": "b" * 16,
                "name": secret,
                "attributes": attr,
                "startTimeUnixNano": _nanos(7),
                "endTimeUnixNano": _nanos(8),
                "status": {"code": 2},
            }
        ],
    )
    runner = CliRunner()
    captured = tmp_path / "stripped"
    args = [
        "capture",
        str(collector),
        str(captured),
        "--incident-id",
        "ingest-smoke",
        "--start",
        _BASE.isoformat(),
        "--end",
        _probe(13, 204).observed_at.isoformat(),
        "--strip-content",
    ]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["content_profile"] == "strip-content"
    live = OTLPFileReader(
        collector,
        incident_id="ingest-smoke",
        window=TimeWindow(start=_BASE, end=_probe(13, 204).observed_at),
        strip_content=True,
    )
    offline = ReplayReader.from_bundle(captured)
    assert live.incident == offline.incident
    observed = TimeWindow(start=_BASE, end=_probe(13, 204).observed_at)
    query = LogQuery(window=observed)
    assert live.search_logs(query) == offline.search_logs(query)
    assert all(not record.body for record in offline.search_logs(query).records)

    probes = tmp_path / "probes.jsonl"
    probes.write_text(
        "\n".join(
            _probe(t, 500 if 5 <= t <= 9 else 204).model_dump_json() for t in range(14)
        )
        + "\n"
    )
    run = tmp_path / "run"
    opts = ["--window-seconds", "4", "--strip-content"]
    source = collector
    if source_mode == "bundle":
        source = tmp_path / "raw-bundle"
        OTLPFileReader(
            collector,
            incident_id="original",
            window=TimeWindow(
                start=_BASE,
                end=_probe(13, 204).observed_at,
            ),
        ).export_bundle(source)
        opts += ["--bundle-input"]
    command = "watch" if source_mode == "watch" else "triage"
    if command == "watch":
        opts += ["--idle-timeout", "0.15", "--settle-seconds", "0"]
    result = runner.invoke(app, [command, str(probes), str(source), str(run), *opts])
    assert result.exit_code == 0, result.output
    (entry,) = TriageRun.model_validate_json((run / "triage.json").read_bytes()).entries
    assert entry.investigation is not None and entry.investigation.log_contains is None
    assert entry.investigation.candidates[0].service.name == "cart"
    assert len(entry.investigation.calls) == 3
    case = run / entry.incident_id
    reader = ReplayReader.from_bundle(case / "bundle")
    assert reader.incident.content_profile == "strip-content"
    logs = reader.search_logs(LogQuery(window=entry.window))
    assert len(logs.records) == 4 and all(
        not log.body and not log.severity_text and not log.attributes
        for log in logs.records
    )
    (trace,) = reader.get_traces(TraceQuery(window=entry.window)).records
    assert trace.name == "operation" and trace.attributes == {
        "otel.status_code": "ERROR"
    }
    assert all(
        not point.attributes
        for point in reader.query_metrics(MetricQuery(window=entry.window)).records
    )
    for file in run.rglob("*.json"):
        assert secret not in file.read_text()
    verified = runner.invoke(app, ["verify", str(run)])
    assert verified.exit_code == 0, verified.output
    assert json.loads(verified.stdout)["verified_queries"] == 3
    invalid = runner.invoke(
        app,
        [
            command,
            str(probes),
            str(source),
            str(tmp_path / "invalid"),
            *opts,
            "--log-contains",
            secret,
        ],
    )
    assert invalid.exit_code == 2 and secret not in invalid.output
    assert secret in (collector / "logs.jsonl").read_text()


def test_prepare_triage_replays_multiple_runs_without_reusing_alert_ids(
    tmp_path: Path,
) -> None:
    source = tmp_path / "collector"
    source.mkdir()
    _write_signal(
        source,
        "metrics",
        "resourceMetrics",
        "scopeMetrics",
        "metrics",
        [
            {
                "name": "error_rate",
                "gauge": {
                    "dataPoints": [
                        {"timeUnixNano": _nanos(t), "asDouble": 0.9 if t >= 6 else 0.1}
                        for t in range(16)
                    ]
                },
            }
        ],
    )
    outcomes = [
        _probe(second, 500 if 5 <= second <= 9 else 204) for second in range(14)
    ]
    runs = [tmp_path / "PRIVATE_RUN_A", tmp_path / "PRIVATE_RUN_B"]
    # Different capture windows keep these two alert-0001 bundles distinct.
    for run, width in zip(runs, (3, 4), strict=True):
        triage_probes(outcomes, source, run, window=timedelta(seconds=width))
        (run / "alert-0001" / "bundle" / "truth.json").write_text("PRIVATE_EVALUATOR")
    saved = TriageRun.model_validate_json((runs[0] / "triage.json").read_bytes())
    (first,) = saved.entries
    assert first.investigation is not None
    legacy = first.model_copy(
        update={
            "investigation": first.investigation.model_copy(
                update={"reference": None, "incident": None}
            )
        }
    )
    pending = first.model_copy(
        update={
            "incident_id": "alert-0002",
            "status": "waiting_for_window",
            "investigation": None,
        }
    )
    (runs[0] / "triage.json").write_text(
        saved.model_copy(update={"entries": (legacy, pending)}).model_dump_json()
    )

    runner = CliRunner()
    output = tmp_path / "benchmark"
    command = ["benchmark", "prepare-triage"]
    prepared = runner.invoke(app, [*command, str(output), *map(str, runs)])
    assert prepared.exit_code == 0, prepared.output
    spec = output / "benchmark.json"
    manifest = json.loads(spec.read_text())
    ids = [case["id"] for case in manifest["cases"]]
    assert len(set(ids)) == 2 and all(ident.startswith("case-") for ident in ids)
    assert manifest["window_seconds"] == 4
    assert [case["incident_at"] for case in manifest["cases"]] == [
        "2026-01-01T00:00:06Z",
        "2026-01-01T00:00:06Z",
    ]
    assert (
        "PRIVATE_RUN" not in spec.read_text() and "alert-0001" not in spec.read_text()
    )
    mapping = json.loads((output / "evaluator" / "case-map.json").read_text())
    assert mapping["cases"] == [
        {"run": index, "alert_id": "alert-0001", "id": ident}
        for index, ident in enumerate(ids, 1)
    ]
    assert mapping["skipped"] == [
        {"run": 1, "alert_id": "alert-0002", "status": "waiting_for_window"}
    ]
    for ident in ids:
        bundle = output / "bundles" / ident
        assert {path.name for path in bundle.iterdir()} == {
            "manifest.json",
            "metrics.parquet",
            "services.parquet",
        }
        assert ReplayReader.from_bundle(bundle).incident.incident_id == ident
    assert not (output / "evaluator" / "labels.json").exists()

    result_dir = tmp_path / "replay"
    predicted = runner.invoke(
        app,
        ["benchmark", "predict", str(spec), str(output / "bundles"), str(result_dir)],
    )
    assert predicted.exit_code == 0, predicted.output
    ledger_path = result_dir / "predictions.json"
    log = json.loads(ledger_path.read_text())
    rows = [
        row
        for row in log["predictions"]
        if row["condition"] == "full" and row["arm"] == "fixed"
    ]
    assert [row["report"]["reference"]["start"] for row in rows] == [
        "2026-01-01T00:00:03Z",
        "2026-01-01T00:00:02Z",
    ]
    assert [row["report"]["incident"]["end"] for row in rows] == [
        "2026-01-01T00:00:09Z",
        "2026-01-01T00:00:10Z",
    ]
    assert all(
        row["report"]["candidates"][0]["service"]["name"] == "cart" for row in rows
    )
    labels = output / "evaluator" / "labels.json"
    labels.write_text(
        json.dumps(
            {"cases": [{"id": ident, "services": [{"name": "cart"}]} for ident in ids]}
        )
    )
    scored = runner.invoke(app, ["benchmark", "score", str(ledger_path), str(labels)])
    assert scored.exit_code == 0, scored.output
    assert json.loads(scored.stdout)["summaries"][0]["operational_top1"] == 1

    reordered = tmp_path / "reordered"
    result = runner.invoke(app, [*command, str(reordered), *map(str, reversed(runs))])
    assert result.exit_code == 0, result.output
    reordered_cases = json.loads((reordered / "benchmark.json").read_text())["cases"]
    assert [case["id"] for case in reordered_cases] == list(reversed(ids))

    copied = tmp_path / "copy-of-a"
    copytree(runs[0], copied)
    duplicate = tmp_path / "duplicate"
    rejected = runner.invoke(app, [*command, str(duplicate), str(runs[0]), str(copied)])
    assert rejected.exit_code == 1 and "duplicate alert bundle" in rejected.stderr
    assert not duplicate.exists()


def test_defers_partial_windows_and_keeps_zero_alert_control(tmp_path: Path) -> None:
    health = triage_probes(
        [_probe(0, 500), _probe(1, 204)], tmp_path, tmp_path / "healthy"
    )
    assert not health.entries
    partial = triage_probes(
        [_probe(0, 204), _probe(4, 500), _probe(5, 500)],
        tmp_path,
        tmp_path / "partial",
        window=timedelta(seconds=4),
    )
    assert partial.entries[0].status == "waiting_for_window"
    assert not (tmp_path / "partial" / partial.entries[0].incident_id).exists()
    missing = triage_probes(
        [_probe(0, 204), _probe(4, 500), _probe(5, 500), _probe(9, 204)],
        tmp_path,
        tmp_path / "missing",
        window=timedelta(seconds=4),
    )
    assert missing.entries[0].status == "missing_telemetry"


def test_watch_tails_only_complete_lines_and_publishes_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from siops import watch

    probes = tmp_path / "probes.jsonl"
    probes.write_text(_probe(0, 204).model_dump_json() + "\n", encoding="utf-8")
    output = tmp_path / "watch"
    events: list[WatchEvent] = []
    ticks = 0.0
    chunks = iter(
        [
            _probe(5, 500).model_dump_json(),
            "\n" + _probe(6, 500).model_dump_json() + "\n",
            _probe(8, 204).model_dump_json() + "\n",
            _probe(10, 204).model_dump_json() + "\n",
        ]
    )

    def sleep_and_append(seconds: float) -> None:
        nonlocal ticks
        if ticks < 2:
            assert not events
        with probes.open("a", encoding="utf-8") as handle:
            handle.write(next(chunks, ""))
        ticks += seconds

    def emit(event: WatchEvent) -> None:
        persisted = TriageRun.model_validate_json((output / "triage.json").read_bytes())
        assert persisted.entries == (event.entry,)
        events.append(event)

    monkeypatch.setattr(watch, "monotonic", lambda: ticks)
    monkeypatch.setattr(watch, "sleep", sleep_and_append)
    result = watch_probes(
        probes,
        output,
        TriageSession(tmp_path, window=timedelta(seconds=4)),
        emit=emit,
        settle=timedelta(0),
        poll_interval=1,
        idle_timeout=5,
    )
    assert [event.action for event in events] == ["opened", "recovered", "finished"]
    assert events[0].entry.status == "waiting_for_window"
    assert events[0].entry.alert.detected_at == _probe(6, 500).observed_at
    assert events[-1].entry.status == "missing_telemetry"
    assert result.entries == (events[-1].entry,)


@pytest.mark.parametrize("command", ["triage", "watch"])
def test_alert_commands_use_priorities_from_the_captured_inventory(
    tmp_path: Path, command: str
) -> None:
    collector = tmp_path / "collector"
    collector.mkdir()
    _write_signal(
        collector,
        "metrics",
        "resourceMetrics",
        "scopeMetrics",
        "metrics",
        [
            {
                "name": "error_rate",
                "gauge": {
                    "dataPoints": [
                        {"timeUnixNano": _nanos(t), "asDouble": 0.9 if t >= 6 else 0.1}
                        for t in range(2, 10)
                    ]
                },
            }
        ],
    )
    metrics = collector / "metrics.jsonl"
    batch = json.loads(metrics.read_text())
    resources = batch["resourceMetrics"]
    for name, namespace in (
        ("checkout", "east"),
        ("checkout", "west"),
        ("payment", "west"),
    ):
        resources.append(
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": name}},
                        {
                            "key": "service.namespace",
                            "value": {"stringValue": namespace},
                        },
                    ]
                },
                "scopeMetrics": resources[0]["scopeMetrics"],
            }
        )
    metrics.write_text(json.dumps(batch) + "\n", encoding="utf-8")
    probes = tmp_path / "probes.jsonl"
    probes.write_text(
        "\n".join(
            _probe(t, 500 if 5 <= t <= 8 else 204).model_dump_json() for t in range(12)
        )
        + "\n",
        encoding="utf-8",
    )
    out = tmp_path / command
    target = ServiceId(name="payment", namespace="west")
    options = (
        ["--idle-timeout", "0.1", "--settle-seconds", "0"] if command == "watch" else []
    )
    cli = CliRunner()
    result = cli.invoke(
        app,
        [
            command,
            str(probes),
            str(collector),
            str(out),
            *options,
            "--window-seconds",
            "4",
            "--queries",
            "1",
            "--explore-services",
            "2",
            "--prioritize-service",
            "absent",
            "--prioritize-service",
            "checkout",
            "--prioritize-service",
            target.model_dump_json(),
        ],
    )
    assert result.exit_code == 0, result.output
    (entry,) = TriageRun.model_validate_json((out / "triage.json").read_bytes()).entries
    assert entry.investigation is not None
    assert entry.investigation.explore_services == 1
    (call,) = entry.investigation.calls
    assert call.service == target
    assert entry.investigation.candidates[0].service == target
    if command == "watch":
        events = [
            WatchEvent.model_validate_json(line) for line in result.stdout.splitlines()
        ]
        assert [event.action for event in events] == ["opened", "recovered", "finished"]
        assert events[-1].entry == entry

    checked = cli.invoke(app, ["verify", str(out)])
    assert checked.exit_code == 0, checked.output
    replay = cli.invoke(
        app,
        [
            "agent",
            str(out / entry.incident_id / "bundle"),
            "--evidence-dir",
            str(tmp_path / "replay"),
            "--queries",
            "1",
            "--explore-services",
            "2",
            "--window-seconds",
            "4",
            "--prioritize-service",
            target.model_dump_json(),
        ],
    )
    assert replay.exit_code == 0, replay.output
    replayed = json.loads(replay.stdout)
    assert replayed["explore_services"] == 1
    assert (
        replayed["candidates"]
        == entry.investigation.model_dump(mode="json")["candidates"]
    )


def test_session_waits_for_both_probe_coverage_and_collector_settling(
    tmp_path: Path,
) -> None:
    session = TriageSession(tmp_path, window=timedelta(seconds=4))
    for point in (_probe(0, 200), _probe(5, 500), _probe(6, 500), _probe(12, 200)):
        session.observe(point)
    horizon = _BASE + timedelta(seconds=10)
    assert not list(
        session.investigate_ready(
            tmp_path, settled_through=horizon - timedelta(milliseconds=1)
        )
    )
    assert (
        list(session.investigate_ready(tmp_path, settled_through=horizon))[0].status
        == "missing_telemetry"
    )
    assert not list(session.investigate_ready(tmp_path, settled_through=horizon))
