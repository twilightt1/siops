"""Trigger the OpenTelemetry Demo's cart flag on the isolated loopback stack."""

import argparse
import json
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection
from pathlib import Path
from time import monotonic, sleep

_BODY = json.dumps({"userId": "siops-live-demo"})


def call(port: int) -> int:
    connection = HTTPConnection("127.0.0.1", port, timeout=6)
    try:
        connection.request(
            "DELETE",
            "/api/cart",
            body=_BODY,
            headers={"Content-Type": "application/json"},
        )
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


def replace(path: Path, data: str) -> None:
    staging = path.with_name("." + path.name + ".siops-tmp")
    with staging.open("x", encoding="utf-8") as handle:
        handle.write(data)
    staging.replace(path)


def observe(port: int, seconds: int) -> list[int]:
    statuses = []
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        statuses.append(call(port))
        sleep(0.4)
    return statuses


def run(args: argparse.Namespace) -> None:
    args.output.mkdir(exist_ok=False)
    flags_path = args.flags / "demo.flagd.json"
    original = flags_path.read_text(encoding="utf-8")
    flags = json.loads(original)
    flag = flags["flags"]["cartFailure"]
    if flag["defaultVariant"] != "off" or flag["variants"]["100%"] != 1:
        raise ValueError("expected the original OpenTelemetry Demo cart flag")

    baseline = observe(args.port, args.window)
    if not baseline or any(status != 204 for status in baseline):
        raise RuntimeError(f"baseline cart requests did not all succeed: {baseline}")
    flag["defaultVariant"] = "100%"
    changed_at = datetime.now(UTC)
    replace(flags_path, json.dumps(flags))
    try:
        deadline = monotonic() + 20
        while (status := call(args.port)) < 500:
            if monotonic() >= deadline:
                raise RuntimeError("the demo cart flag did not trigger an HTTP 5xx")
            sleep(0.4)
        alert = datetime.now(UTC)
        during = [status, *observe(args.port, args.window)]
    finally:
        replace(flags_path, original)

    width = timedelta(seconds=args.window)
    public = {
        "incident_id": "live-001",
        "alert_at": alert.isoformat(),
        "start": (alert - width).isoformat(),
        "end": (alert + width).isoformat(),
    }
    (args.output / "alert.json").write_text(json.dumps(public, indent=2) + "\n")
    evaluator = args.output / "evaluator"
    evaluator.mkdir()
    truth = {
        "incident_id": public["incident_id"],
        "culprit": "cart",
        "flag": "cartFailure",
        "changed_at": changed_at.isoformat(),
        "baseline_statuses": baseline,
        "incident_statuses": during,
    }
    (evaluator / "truth.json").write_text(json.dumps(truth, indent=2) + "\n")
    print(json.dumps(public))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18080)
    parser.add_argument("--window", type=int, default=30, choices=(15, 30, 60))
    parser.add_argument("--flags", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    run(parser.parse_args())
