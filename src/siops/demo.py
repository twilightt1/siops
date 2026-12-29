"""Generate a small synthetic incident and run the local capture workflow."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from siops.alerts import ProbeOutcome
from siops.export import export_triage_run
from siops.report import render_triage_report
from siops.telemetry import ServiceId
from siops.triage import triage_probes

_START = datetime(2026, 1, 1, tzinfo=UTC)
_SERVICES = ("checkout", "inventory")
_SAMPLE_SECONDS = range(0, 121, 3)
_FAILURE_SECONDS = range(57, 93)


def _write_otlp(
    path: Path,
    resources: str,
    scopes: str,
    records: str,
    by_service: dict[str, list[dict[str, object]]],
) -> None:
    batch = {
        resources: [
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": service}}
                    ],
                },
                scopes: [{records: rows}],
            }
            for service, rows in by_service.items()
        ]
    }
    path.write_text(json.dumps(batch) + "\n", encoding="utf-8")


def _write_telemetry(directory: Path) -> None:
    directory.mkdir()
    metrics: dict[str, list[dict[str, object]]] = {}
    traces: dict[str, list[dict[str, object]]] = {}
    logs: list[dict[str, object]] = []
    for index, service in enumerate(_SERVICES):
        points: list[dict[str, object]] = []
        spans: list[dict[str, object]] = []
        for second in _SAMPLE_SECONDS:
            start = (int(_START.timestamp()) + second) * 10**9
            degraded = service == "inventory" and second in _FAILURE_SECONDS
            duration_ms = 35 + second % 7 + (260 if degraded else 0)
            trace_id = f"{second + 1:032x}"
            span_id = f"{2 * second + index + 1:016x}"
            points.append({"timeUnixNano": str(start), "asDouble": duration_ms})
            span: dict[str, object] = {
                "traceId": trace_id,
                "spanId": span_id,
                "name": "request",
                "startTimeUnixNano": str(start),
                "endTimeUnixNano": str(start + duration_ms * 10**6),
            }
            if index:
                span["parentSpanId"] = f"{2 * second + 1:016x}"
            if degraded:
                span["status"] = {"code": 2}
                logs.append(
                    {
                        "timeUnixNano": str(start),
                        "traceId": trace_id,
                        "spanId": span_id,
                        "severityText": "ERROR",
                        "body": {"stringValue": "error: inventory request timed out"},
                    }
                )
            spans.append(span)
        metrics[service] = [
            {"name": "request.duration", "unit": "ms", "gauge": {"dataPoints": points}}
        ]
        traces[service] = spans

    _write_otlp(
        directory / "metrics.jsonl",
        "resourceMetrics",
        "scopeMetrics",
        "metrics",
        metrics,
    )
    _write_otlp(
        directory / "logs.jsonl",
        "resourceLogs",
        "scopeLogs",
        "logRecords",
        {"inventory": logs},
    )
    _write_otlp(
        directory / "traces.jsonl", "resourceSpans", "scopeSpans", "spans", traces
    )


def create_demo(output: Path) -> None:
    """Write synthetic inputs, a triage run, its HTML report and a verified ZIP."""
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"expected a new output directory: {output}")
    with TemporaryDirectory(prefix=".siops-demo-", dir=output.parent) as temporary:
        staging = Path(temporary) / "demo"
        staging.mkdir()
        telemetry = staging / "otlp"
        _write_telemetry(telemetry)
        monitor = ServiceId(name="checkout")
        probes = [
            ProbeOutcome(
                observed_at=_START + timedelta(seconds=second),
                service=monitor,
                status=503 if second in _FAILURE_SECONDS else 204,
            )
            for second in _SAMPLE_SECONDS
        ]
        (staging / "probes.jsonl").write_text(
            "".join(probe.model_dump_json() + "\n" for probe in probes),
            encoding="utf-8",
        )

        run = staging / "triage"
        triage_probes(probes, telemetry, run)
        render_triage_report(run, staging / "report.html")
        export_triage_run(run, staging / "incident.zip")
        staging.rename(output)
