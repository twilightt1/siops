"""Collect probes on the isolated OpenTelemetry Demo storefront."""

import argparse
import json
from contextlib import nullcontext
from datetime import UTC, datetime
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from time import monotonic, sleep

from run_cart_incident import call, replace

from siops.alerts import ProbeOutcome
from siops.telemetry import ServiceId

_MONITOR = ServiceId(name="storefront")
_CAUSE = "cart"
_CROSSOVER_MONITORS = {
    "cart": ServiceId(name="storefront-cart"),
    "product-catalog": ServiceId(name="storefront-item"),
}
_VARIANTS = {
    "sham": ("off", 0.8),
    "transient": ("100%", 0.8),
    "sustained": ("100%", 36),
}
_BEFORE = 36
_AFTER = 36
_WORKLOAD = (
    ("/api/currency", ServiceId(name="storefront-currency")),
    (
        "/api/recommendations?productIds=OLJCESPC7Z&sessionId=siops&currencyCode=USD",
        ServiceId(name="storefront-recommendations"),
    ),
)


def get(port: int, path: str) -> int:
    connection = HTTPConnection("127.0.0.1", port, timeout=6)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


def product(port: int) -> int:
    return get(port, "/api/products/OLJCESPC7Z?currencyCode=USD")


def collect(
    port: int,
    flags_file: Path,
    scenario: str,
    output: Path,
    target: str | None,
    expanded_workload: bool = False,
) -> None:
    output.mkdir(exist_ok=False)
    evaluator = output / "evaluator"
    evaluator.mkdir()
    original = flags_file.read_text(encoding="utf-8")
    config = json.loads(original)
    flags = config["flags"]
    cart_flag = flags["cartFailure"]
    if cart_flag["defaultVariant"] != "off" or cart_flag["variants"]["100%"] != 1:
        raise ValueError("expected the original OpenTelemetry Demo cart flag")
    variant, duration = _VARIANTS[scenario]
    probes = [(call, _MONITOR)]
    if target is not None:
        probes = [
            (call, _CROSSOVER_MONITORS["cart"]),
            (product, _CROSSOVER_MONITORS["product-catalog"]),
        ]
    if target == "product-catalog":
        flag = flags["productCatalogFailure"]
        condition = flag["targeting"]["if"]
        if condition[1:] != ["off", "off"] or flag["variants"]["on"] is not True:
            raise ValueError("expected the original OpenTelemetry Demo catalog flag")
        condition[1] = "on" if scenario != "sham" else "off"
    else:
        cart_flag["defaultVariant"] = variant

    background = (
        (output / "workload.jsonl").open("x", encoding="utf-8")
        if expanded_workload
        else nullcontext()
    )
    with (
        (output / "probes.jsonl").open("x", encoding="utf-8") as stream,
        background as workload,
    ):

        def observe(seconds: float) -> None:
            deadline = monotonic() + seconds
            while monotonic() < deadline:
                for probe, service in probes:
                    try:
                        status = probe(port)
                    except (TimeoutError, OSError, HTTPException):
                        status = None
                    sample = ProbeOutcome(
                        observed_at=datetime.now(UTC), service=service, status=status
                    )
                    stream.write(sample.model_dump_json() + "\n")
                stream.flush()
                if workload is not None:
                    for path, service in _WORKLOAD:
                        try:
                            status = get(port, path)
                        except (TimeoutError, OSError, HTTPException):
                            status = None
                        sample = ProbeOutcome(
                            observed_at=datetime.now(UTC),
                            service=service,
                            status=status,
                        )
                        workload.write(sample.model_dump_json() + "\n")
                    workload.flush()
                sleep(0.45)

        observe(_BEFORE)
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
        "culprit": (target or _CAUSE) if scenario != "sham" else None,
        "monitor": (_CROSSOVER_MONITORS[target] if target else _MONITOR).name,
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
    parser.add_argument("--target", choices=sorted(_CROSSOVER_MONITORS))
    parser.add_argument("--expanded-workload", action="store_true")
    options = parser.parse_args()
    collect(
        options.port,
        options.flags / "demo.flagd.json",
        options.scenario,
        options.output,
        options.target,
        options.expanded_workload,
    )
