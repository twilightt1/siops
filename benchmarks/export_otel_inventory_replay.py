"""Export replay inputs and evaluator labels from the isolated demo fixture."""

import argparse
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from typing import Literal

from otel_demo_e2e import cases
from otel_rca_factorial import _DETECTION_FAILURES, _EXPANDED
from otel_replay_windows import ReplayWindow, ReplayWindows
from re2_ob_rca import write

from siops.adapters.otlp import OTLPFileReader
from siops.alerts import ProbeOutcome
from siops.telemetry import (
    Availability,
    MetricPoint,
    MetricQuery,
    ServiceId,
    Signal,
    TimeWindow,
    TraceQuery,
    TraceSpan,
)
from siops.telemetry.bundle import write_incident_bundle
from siops.telemetry.models import TelemetryModel, UtcTimestamp
from siops.telemetry.replay import ReplayReader

_MONITORS = ("storefront-cart", "storefront-item")
_SOURCE = "otel-demo-replay"
_EXPORT_LIMIT = 100_000


class EvaluatorLabel(TelemetryModel):
    changed_at: UtcTimestamp
    restored_at: UtcTimestamp
    culprit: Literal["cart", "product-catalog"] | None
    monitor: Literal["storefront-cart", "storefront-item"]
    scenario: Literal["sham", "transient", "sustained"]


def public_metrics(points: Iterable[MetricPoint]) -> Iterator[MetricPoint]:
    for point in points:
        if not re.fullmatch(r"[a-z][a-z0-9_.]{0,95}", point.name) or (
            point.unit and not re.fullmatch(r"[a-zA-Z0-9%{}_-]{1,24}", point.unit)
        ):
            raise ValueError("unexpected metric name or unit in the demo fixture")
        yield MetricPoint(
            service=point.service,
            timestamp=point.timestamp,
            name=point.name,
            value=point.value,
            unit=point.unit,
            source=_SOURCE,
        )


def public_traces(spans: Iterable[TraceSpan]) -> Iterator[TraceSpan]:
    trace_ids: dict[str, str] = {}
    span_ids: dict[tuple[str, str], str] = {}
    for span in spans:
        trace_id = trace_ids.setdefault(span.trace_id, f"{len(trace_ids) + 1:032x}")
        span_id = span_ids.setdefault(
            (span.trace_id, span.span_id), f"{len(span_ids) + 1:016x}"
        )
        parent_id = None
        if span.parent_span_id is not None:
            parent_id = span_ids.setdefault(
                (span.trace_id, span.parent_span_id), f"{len(span_ids) + 1:016x}"
            )
        yield TraceSpan(
            service=span.service,
            source=_SOURCE,
            trace_id=trace_id,
            span_id=span_id,
            parent_span_id=parent_id,
            name="span",
            start=span.start,
            end=span.end,
            attributes={"otel.status_code": "ERROR"}
            if span.attributes.get("otel.status_code") == "ERROR"
            else {},
        )


def export_bundle(
    reader: OTLPFileReader | ReplayReader, destination: Path, window: TimeWindow
) -> None:
    incident = reader.incident
    inventory = reader.get_services().records
    if tuple(sorted(service.name for service in inventory)) != _EXPANDED or any(
        service.namespace != "opentelemetry-demo" or service.environment is not None
        for service in inventory
    ):
        raise ValueError("expected a bundle from the six-service demo fixture")
    metrics = reader.query_metrics(MetricQuery(window=window, limit=_EXPORT_LIMIT))
    traces = reader.get_traces(TraceQuery(window=window, limit=_EXPORT_LIMIT))
    if any(
        result.status is Availability.UNAVAILABLE
        or result.truncated
        or any(record.service not in inventory for record in result.records)
        for result in (metrics, traces)
    ):
        raise ValueError("expected complete metrics and traces from the demo inventory")
    destination.parent.mkdir(exist_ok=True)
    write_incident_bundle(
        destination,
        incident=incident.model_copy(
            update={
                "available_signals": (Signal.METRICS, Signal.TRACES),
                "source": _SOURCE,
            }
        ),
        services=inventory,
        metrics=public_metrics(metrics.records),
        traces=public_traces(traces.records),
    )


def export_windows(source: Path, destination: Path) -> None:
    windows = ReplayWindows.from_triage(source / "triage.json")
    if windows.failures != _DETECTION_FAILURES or windows.window_seconds != 30:
        raise ValueError("expected the fixed detector and 30-second windows")
    destination.mkdir(parents=True)
    write(destination / "windows.json", windows.model_dump(mode="json"))
    for entry in windows.entries:
        validate_monitor(entry.alert.service)
        if entry.status == "investigated":
            bundle = Path(entry.incident_id) / "bundle"
            reader = ReplayReader.from_bundle(source / bundle)
            validate_window(reader, entry)
            export_bundle(reader, destination / bundle, entry.window)


def validate_monitor(monitor: ServiceId) -> None:
    if (
        monitor.name not in _MONITORS
        or monitor.namespace is not None
        or monitor.environment is not None
    ):
        raise ValueError("expected a storefront monitor from the demo fixture")


def validate_window(reader: ReplayReader, entry: ReplayWindow) -> None:
    incident = reader.incident
    if (
        incident.incident_id != entry.incident_id
        or incident.observation_start != entry.window.start
        or incident.observation_end != entry.window.end
    ):
        raise ValueError("expected a bundle for the recorded alert window")


def export_episode(
    collector: Path, episode: Path, destination: Path, incident_id: str
) -> None:
    probes = [
        ProbeOutcome.model_validate_json(line)
        for line in (episode / "probes.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    if tuple(sorted({probe.service.name for probe in probes})) != _MONITORS:
        raise ValueError("expected both storefront probe streams")
    for probe in probes:
        validate_monitor(probe.service)
    window = TimeWindow(start=probes[0].observed_at, end=probes[-1].observed_at)
    reader = OTLPFileReader(collector, incident_id=incident_id, window=window)
    destination.mkdir(parents=True)
    export_bundle(reader, destination / "telemetry", window)
    with (destination / "probes.jsonl").open("x", encoding="utf-8") as stream:
        for probe in probes:
            stream.write(probe.model_dump_json() + "\n")


def export_replay(
    source: Path, evaluator: Path, output: Path, *, from_capture: bool = False
) -> None:
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    with TemporaryDirectory(dir=output.parent, prefix=".otel-replay-") as temporary:
        staging = Path(temporary) / "replay"
        inputs = staging / "inputs"
        labels = staging / "labels"
        for session, case in cases("crossover"):
            episode = Path(session) / case
            if from_capture:
                export_episode(
                    source / session / "otlp",
                    source / episode,
                    inputs / episode,
                    f"{session}-{case}",
                )
            else:
                suffix = episode / str(_DETECTION_FAILURES)
                export_windows(source / suffix, inputs / suffix)
            label = Path(session) / case / "evaluator" / "truth.json"
            truth = EvaluatorLabel.model_validate_json((evaluator / label).read_bytes())
            if (truth.culprit is None) != (truth.scenario == "sham") or (
                truth.changed_at >= truth.restored_at
            ):
                raise ValueError("invalid demo evaluator label")
            (labels / label).parent.mkdir(parents=True)
            write(labels / label, truth.model_dump(mode="json"))
        license_path = Path(__file__).resolve().parents[1] / "LICENSE"
        for directory in (inputs, labels):
            copyfile(license_path, directory / "LICENSE")
        staging.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--predictions", type=Path)
    sources.add_argument("--capture", type=Path)
    parser.add_argument("--evaluator", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    export_replay(
        args.capture if args.capture else args.predictions,
        args.evaluator,
        args.output,
        from_capture=args.capture is not None,
    )
