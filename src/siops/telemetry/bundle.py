"""Write normalized incident telemetry to a label-free Parquet bundle."""

import json
from collections.abc import Iterable
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]

from .models import (
    Incident,
    LogRecord,
    MetricPoint,
    ServiceId,
    Signal,
    TimeWindow,
    TraceSpan,
)

_STRING = pa.string()
# The bundle schema uses UTC microseconds without per-value timezone metadata.
_TIME = pa.timestamp("us")
_IDENTITY = pa.schema(
    [("name", _STRING), ("namespace", _STRING), ("environment", _STRING)]
)
_COMMON = [
    ("ordinal", pa.int64()),
    ("service", pa.struct(list(_IDENTITY))),
    ("source", _STRING),
    ("attributes_json", _STRING),
]
_SIGNAL_SCHEMAS = {
    Signal.METRICS: pa.schema(
        _COMMON
        + [
            ("timestamp", _TIME),
            ("name", _STRING),
            ("value", pa.float64()),
            ("unit", _STRING),
        ]
    ),
    Signal.LOGS: pa.schema(
        _COMMON
        + [
            ("timestamp", _TIME),
            ("body", _STRING),
            ("severity_text", _STRING),
            ("trace_id", _STRING),
            ("span_id", _STRING),
        ]
    ),
    Signal.TRACES: pa.schema(
        _COMMON
        + [
            ("start", _TIME),
            ("end", _TIME),
            ("trace_id", _STRING),
            ("span_id", _STRING),
            ("parent_span_id", _STRING),
            ("name", _STRING),
        ]
    ),
}
_SIGNAL_TYPES = {
    Signal.METRICS: MetricPoint,
    Signal.LOGS: LogRecord,
    Signal.TRACES: TraceSpan,
}
_SignalRecord = MetricPoint | LogRecord | TraceSpan


def _write_signal(
    path: Path, signal: Signal, records: Iterable[_SignalRecord], window: TimeWindow
) -> None:
    schema = _SIGNAL_SCHEMAS[signal]
    numbered = enumerate(records)
    with pq.ParquetWriter(path, schema, compression="zstd") as writer:
        while batch := list(islice(numbered, 16_384)):
            rows: list[dict[str, object]] = []
            for ordinal, record in batch:
                if not isinstance(record, _SIGNAL_TYPES[signal]):
                    raise ValueError(f"invalid record type for {signal.value}")
                time = (
                    record.start if isinstance(record, TraceSpan) else record.timestamp
                )
                if not window.contains(time):
                    raise ValueError(
                        f"{signal.value} record is outside the observation window"
                    )
                row = record.model_dump(exclude={"attributes"})
                row["ordinal"] = ordinal
                row["attributes_json"] = (
                    json.dumps(record.attributes, allow_nan=False)
                    if record.attributes
                    else "{}"
                )
                rows.append(row)
            writer.write_table(pa.Table.from_pylist(rows, schema=schema))


def write_incident_bundle(
    directory: Path,
    *,
    incident: Incident,
    services: Iterable[ServiceId],
    metrics: Iterable[MetricPoint] | None = None,
    logs: Iterable[LogRecord] | None = None,
    traces: Iterable[TraceSpan] | None = None,
) -> Path:
    """Publish a new bundle from streams in reader order.

    An absent stream is unavailable, while an empty iterable creates an empty
    Parquet file. The destination must be new and its parent must exist.
    """
    if directory.exists() or directory.is_symlink():
        raise FileExistsError(directory)
    streams: dict[Signal, Iterable[_SignalRecord] | None] = {
        Signal.METRICS: metrics,
        Signal.LOGS: logs,
        Signal.TRACES: traces,
    }
    if {signal for signal, stream in streams.items() if stream is not None} != set(
        incident.available_signals
    ):
        raise ValueError("bundle streams must match the incident's available signals")
    window = TimeWindow(start=incident.observation_start, end=incident.observation_end)
    with TemporaryDirectory(prefix=".bundle-", dir=directory.parent) as temporary:
        staging = Path(temporary) / "data"
        staging.mkdir()
        for signal, stream in streams.items():
            if stream is not None:
                _write_signal(
                    staging / f"{signal.value}.parquet", signal, stream, window
                )
        inventory = [service.model_dump() for service in dict.fromkeys(services)]
        pq.write_table(
            pa.Table.from_pylist(inventory, schema=_IDENTITY),
            staging / "services.parquet",
        )
        (staging / "manifest.json").write_text(
            incident.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
        staging.rename(directory)
    return directory
