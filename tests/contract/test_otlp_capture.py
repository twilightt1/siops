"""Collector capture and replay use the same windowed telemetry contract."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from siops.adapters.otlp import OTLPFileReader
from siops.cli import app
from siops.telemetry import (
    Availability,
    LogQuery,
    MetricQuery,
    ServiceId,
    TelemetryReader,
    TimeWindow,
    TraceQuery,
)
from siops.telemetry.replay import ReplayReader

_START = datetime(2026, 1, 1, tzinfo=UTC)
_WINDOW = TimeWindow(start=_START, end=_START + timedelta(seconds=10))
_SERVICE = ServiceId(name="cart", namespace="demo")
_NANO = 1_767_225_600_000_000_000


def _batch(resources: str, scopes: str, records: str, rows: list[object]) -> str:
    attributes = [
        {"key": "service.name", "value": {"stringValue": "cart"}},
        {"key": "service.namespace", "value": {"stringValue": "demo"}},
    ]
    return (
        json.dumps(
            {
                resources: [
                    {
                        "resource": {"attributes": attributes},
                        scopes: [{records: rows}],
                    }
                ]
            }
        )
        + "\n"
    )


def test_capture_matches_replay(tmp_path: Path) -> None:
    source = tmp_path / "collector"
    source.mkdir()
    points = [
        {"timeUnixNano": str(_NANO + offset * 10**9), "asInt": str(offset)}
        for offset in (0, 4, 10)
    ]
    (source / "metrics.jsonl").write_text(
        _batch(
            "resourceMetrics",
            "scopeMetrics",
            "metrics",
            [{"name": "requests", "sum": {"dataPoints": points}}],
        )
        + '{"resourceMetrics": [',
        encoding="utf-8",
    )
    (source / "logs.jsonl").write_text(
        _batch(
            "resourceLogs",
            "scopeLogs",
            "logRecords",
            [
                {
                    "observedTimeUnixNano": str(_NANO),
                    "body": {"stringValue": "cart request failed"},
                    "severityText": "ERROR",
                }
            ],
        ),
        encoding="utf-8",
    )
    (source / "traces.jsonl").write_text(
        _batch(
            "resourceSpans",
            "scopeSpans",
            "spans",
            [
                {
                    "traceId": "a" * 32,
                    "spanId": "b" * 16,
                    "name": "EmptyCart",
                    "startTimeUnixNano": str(_NANO + 1234),
                    "endTimeUnixNano": str(_NANO + 5678),
                    "status": {"code": 2},
                }
            ],
        ),
        encoding="utf-8",
    )
    (source / "labels.json").write_text(
        '{"culprit": "secret-fixture-only"}', encoding="utf-8"
    )
    output = tmp_path / "live-001"
    capture = CliRunner().invoke(
        app,
        [
            "capture",
            str(source),
            str(output),
            "--incident-id",
            "live-001",
            "--start",
            _WINDOW.start.isoformat(),
            "--end",
            _WINDOW.end.isoformat(),
        ],
    )
    assert capture.exit_code == 0, capture.output
    assert "secret-fixture-only" not in (output / "manifest.json").read_text()
    assert not (output / "labels.json").exists()
    live: TelemetryReader = OTLPFileReader(
        source, incident_id="live-001", window=_WINDOW
    )
    replay: TelemetryReader = ReplayReader.from_bundle(output)
    assert live.get_services() == replay.get_services()
    assert live.get_services().records == (_SERVICE,)
    metric = MetricQuery(window=_WINDOW, service=_SERVICE, name="requests", limit=1)
    metrics = live.query_metrics(metric)
    assert metrics == replay.query_metrics(metric)
    assert metrics.truncated and [row.value for row in metrics.records] == [0.0]
    assert len(live.query_metrics(metric.model_copy(update={"limit": 10})).records) == 2
    log = LogQuery(window=_WINDOW, service=_SERVICE, contains="failed")
    assert live.search_logs(log) == replay.search_logs(log)
    assert live.search_logs(log).records[0].severity_text == "ERROR"
    trace = TraceQuery(window=_WINDOW, service=_SERVICE, trace_id="a" * 32)
    assert live.get_traces(trace) == replay.get_traces(trace)
    assert live.get_traces(trace).records[0].start == _START + timedelta(microseconds=1)


def test_missing_export_and_invalid_batch(tmp_path: Path) -> None:
    logs = tmp_path / "logs.jsonl"
    logs.touch()
    reader = OTLPFileReader(tmp_path, incident_id="live-001", window=_WINDOW)
    assert reader.search_logs(LogQuery(window=_WINDOW)).status is Availability.EMPTY
    assert (
        reader.query_metrics(MetricQuery(window=_WINDOW)).status
        is Availability.UNAVAILABLE
    )

    logs.write_text('{"wrongSignal": []}\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r"invalid logs\.jsonl batch at line 1"):
        OTLPFileReader(tmp_path, incident_id="live-001", window=_WINDOW)
