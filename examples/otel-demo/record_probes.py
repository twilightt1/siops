"""Collect local cart probes for the end-to-end alert benchmark."""

import argparse
import json
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from time import monotonic, sleep

from run_cart_incident import call, replace

from siops.alerts import ProbeOutcome
from siops.telemetry import ServiceId

_MONITOR = ServiceId(name="storefront")
_CAUSE = "cart"
_VARIANTS = {
    "sham": ("off", 0.8),
    "transient": ("100%", 0.8),
    "sustained": ("100%", 36),
}
_BEFORE = 36
_AFTER = 36


def collect(port: int, flags_file: Path, scenario: str, output: Path) -> None:
    output.mkdir(exist_ok=False)
    evaluator = output / "evaluator"
    evaluator.mkdir()
    original = flags_file.read_text(encoding="utf-8")
    config = json.loads(original)
    flag = config["flags"]["cartFailure"]
    if flag["defaultVariant"] != "off" or flag["variants"]["100%"] != 1:
        raise ValueError("expected the original OpenTelemetry Demo cart flag")
    variant, duration = _VARIANTS[scenario]

    with (output / "probes.jsonl").open("x", encoding="utf-8") as stream:

        def observe(seconds: float) -> None:
            deadline = monotonic() + seconds
            while monotonic() < deadline:
                try:
                    status = call(port)
                except (TimeoutError, OSError, HTTPException):
                    status = None
                sample = ProbeOutcome(
                    observed_at=datetime.now(UTC), service=_MONITOR, status=status
                )
                stream.write(sample.model_dump_json() + "\n")
                stream.flush()
                sleep(0.45)

        observe(_BEFORE)
        flag["defaultVariant"] = variant
        change = datetime.now(UTC)
        replace(flags_file, json.dumps(config))
        try:
            observe(duration)
        finally:
            restore = datetime.now(UTC)
            replace(flags_file, original)
        observe(_AFTER)

    latency_target = {
        "scenario": scenario,
        "culprit": _CAUSE if scenario != "sham" else None,
        "changed_at": change.isoformat(),
        "restored_at": restore.isoformat(),
    }
    (evaluator / "truth.json").write_text(
        json.dumps(latency_target, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--flags", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--scenario", required=True, choices=sorted(_VARIANTS))
    options = parser.parse_args()
    collect(
        options.port,
        options.flags / "demo.flagd.json",
        options.scenario,
        options.output,
    )
