"""Create a small, synthetic Incident Bundle for the offline quickstart."""

import argparse
from datetime import UTC, datetime, timedelta
from pathlib import Path

from siops.telemetry import (
    Incident,
    LogRecord,
    MetricPoint,
    ServiceId,
    Signal,
    TraceSpan,
)
from siops.telemetry.bundle import write_incident_bundle


def create_bundle(destination: Path) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    services = [ServiceId(name="checkout"), ServiceId(name="inventory")]
    metrics = []
    logs = []
    traces = []
    for second in range(0, 120, 3):
        timestamp = start + timedelta(seconds=second)
        incident = second >= 60
        trace_id = f"{second + 1:032x}"
        for index, service in enumerate(services):
            degraded = incident and index == 1
            duration = 35 + second % 7 + (260 if degraded else 0)
            span_id = f"{2 * second + index + 1:016x}"
            metrics.append(
                MetricPoint(
                    service=service,
                    source="synthetic",
                    timestamp=timestamp,
                    name="request.duration",
                    value=duration,
                    unit="ms",
                )
            )
            traces.append(
                TraceSpan(
                    service=service,
                    source="synthetic",
                    trace_id=trace_id,
                    span_id=span_id,
                    parent_span_id=f"{2 * second + 1:016x}" if index else None,
                    name="request",
                    start=timestamp,
                    end=timestamp + timedelta(milliseconds=duration),
                )
            )
            if degraded:
                logs.append(
                    LogRecord(
                        service=service,
                        source="synthetic",
                        timestamp=timestamp,
                        body="inventory request latency above limit",
                        severity_text="WARN",
                        trace_id=trace_id,
                        span_id=span_id,
                    )
                )
    incident_metadata = Incident(
        incident_id="quickstart-001",
        observation_start=start,
        observation_end=start + timedelta(seconds=120),
        available_signals=tuple(Signal),
        source="synthetic",
    )
    write_incident_bundle(
        destination,
        incident=incident_metadata,
        services=services,
        metrics=metrics,
        logs=logs,
        traces=traces,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    create_bundle(parser.parse_args().destination)
