"""Verify HTTP outcome recording against a loopback server."""

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from subprocess import DEVNULL, Popen
from threading import Thread
from time import monotonic, sleep, time_ns
from zipfile import ZipFile

from typer.testing import CliRunner

from siops.alerts import ProbeOutcome, detect_alerts
from siops.cli import app
from siops.telemetry import ServiceId
from siops.triage import TriageRun
from siops.watch import WatchEvent


def test_probe_records_http_and_transport_statuses_for_watch(tmp_path: Path) -> None:
    statuses = iter([204, 503, None, 302, 200])
    requests: list[str] = []

    class Endpoint(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            requests.append(self.path)
            status = next(statuses)
            if status is None:
                return
            self.send_response(status)
            if status == 302:
                self.send_header("Location", "/redirect")
            self.end_headers()

    output = tmp_path / "probes.jsonl"
    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            result = CliRunner().invoke(
                app,
                [
                    "probe",
                    f"http://127.0.0.1:{server.server_port}/status?ready=true",
                    str(output),
                    "--service",
                    "storefront",
                    "--namespace",
                    "shop",
                    "--interval",
                    "0.01",
                    "--samples",
                    "5",
                ],
            )
        finally:
            server.shutdown()
            worker.join()
    assert result.exit_code == 0, result.output
    assert requests == ["/status?ready=true"] * 5
    payload = output.read_bytes()
    assert payload.endswith(b"\n") and b"ready=true" not in payload
    rows = [ProbeOutcome.model_validate_json(line) for line in payload.splitlines()]
    assert [row.status for row in rows] == [204, 503, None, 302, 200]
    assert {row.service for row in rows} == {
        ServiceId(name="storefront", namespace="shop")
    }
    (alert,) = detect_alerts(rows)
    assert alert.detected_at == rows[2].observed_at
    assert alert.recovered_at == rows[4].observed_at


def test_probe_rejects_invalid_urls_and_preserves_existing_logs(tmp_path: Path) -> None:
    output = tmp_path / "probes.jsonl"
    runner = CliRunner()
    for url in (
        "file:///tmp",
        "http://user@localhost",
        "http://localhost:bad",
        "http://localhost/#x",
    ):
        result = runner.invoke(
            app, ["probe", url, str(output), "--service", "storefront"]
        )
        assert result.exit_code == 2, result.output
        assert not output.exists()

    output.write_bytes(b"existing content\n")
    result = runner.invoke(
        app, ["probe", "http://127.0.0.1:1", str(output), "--service", "storefront"]
    )
    assert result.exit_code == 2, result.output
    assert output.read_bytes() == b"existing content\n"


def test_http_probe_drives_live_watch_and_verified_export(tmp_path: Path) -> None:
    telemetry = tmp_path / "otlp"
    telemetry.mkdir()
    observations = tmp_path / "probes.jsonl"
    output = tmp_path / "watch"
    samples = 28
    responses = iter(503 if 8 <= i < 17 else 200 for i in range(samples))

    class Health(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            status = next(responses)
            stamp = str(time_ns())
            batches = []
            for service, value in (
                ("cart", 12 if status == 503 else 1),
                ("frontend", 1),
            ):
                batches.append(
                    {
                        "resource": {
                            "attributes": [
                                {
                                    "key": "service.name",
                                    "value": {"stringValue": service},
                                }
                            ]
                        },
                        "scopeMetrics": [
                            {
                                "metrics": [
                                    {
                                        "name": "request_errors",
                                        "gauge": {
                                            "dataPoints": [
                                                {
                                                    "timeUnixNano": stamp,
                                                    "asDouble": value,
                                                }
                                            ]
                                        },
                                    }
                                ]
                            }
                        ],
                    }
                )
            with (telemetry / "metrics.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"resourceMetrics": batches}) + "\n")
            self.send_response(status)
            self.end_headers()

    runner = CliRunner()
    with ThreadingHTTPServer(("127.0.0.1", 0), Health) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        worker.start()
        try:
            with (
                (tmp_path / "probe.stderr").open("w+") as errors,
                Popen(
                    [
                        sys.executable,
                        "-c",
                        "from siops.cli import app; app()",
                        "probe",
                        f"http://127.0.0.1:{server.server_port}/health",
                        str(observations),
                        "--service",
                        "storefront",
                        "--interval",
                        "0.12",
                        "--samples",
                        str(samples),
                    ],
                    stdout=DEVNULL,
                    stderr=errors,
                ) as probe,
            ):
                try:
                    deadline = monotonic() + 12
                    while (
                        not observations.exists()
                        and probe.poll() is None
                        and monotonic() < deadline
                    ):
                        sleep(0.01)
                    assert observations.exists() and probe.poll() is None
                    result = runner.invoke(
                        app,
                        [
                            "watch",
                            str(observations),
                            str(telemetry),
                            str(output),
                            "--window-seconds",
                            "1",
                            "--settle-seconds",
                            "0",
                            "--idle-timeout",
                            "0.8",
                        ],
                    )
                    assert probe.wait(timeout=5) == 0
                finally:
                    if probe.poll() is None:
                        probe.terminate()
        finally:
            server.shutdown()
            worker.join()

    assert result.exit_code == 0, result.output
    events = [
        WatchEvent.model_validate_json(line) for line in result.stdout.splitlines()
    ]
    assert events[0].action == "opened"
    assert sorted(event.action for event in events) == [
        "finished",
        "opened",
        "recovered",
    ]
    (entry,) = TriageRun.model_validate_json(
        (output / "triage.json").read_bytes()
    ).entries
    assert entry.status == "investigated"
    assert entry.alert.service == ServiceId(name="storefront")
    assert entry.alert.recovered_at is not None
    assert entry.investigation is not None
    assert entry.investigation.candidates[0].service == ServiceId(name="cart")

    archive = tmp_path / "incident.zip"
    result = runner.invoke(app, ["export", str(output), str(archive)])
    assert result.exit_code == 0, result.output
    extracted = tmp_path / "received"
    with ZipFile(archive) as zipped:
        zipped.extractall(extracted)
    result = runner.invoke(app, ["verify", str(extracted)])
    assert result.exit_code == 0, result.output
    receipt = json.loads(result.stdout)
    assert receipt["status"] == "verified" and receipt["queries"] == 5

    bundle = extracted / entry.incident_id / "bundle"
    result = runner.invoke(
        app,
        [
            "agent",
            str(bundle),
            "--incident-at",
            entry.alert.detected_at.isoformat(),
            "--window-seconds",
            "1",
            "--evidence-dir",
            str(tmp_path / "replay"),
        ],
    )
    assert result.exit_code == 0, result.output
    replay = json.loads(result.stdout)
    original = entry.investigation.model_dump(mode="json")
    assert replay["candidates"] == original["candidates"]
    assert [call["evidence"] for call in replay["calls"]] == [
        call["evidence"] for call in original["calls"]
    ]
