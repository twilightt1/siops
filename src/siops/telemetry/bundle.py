"""Write normalized incident telemetry to a label-free Parquet bundle."""

import json
from collections.abc import Callable, Iterable
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypeVar

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]

from .content import strip_record_content, stripped_attributes, stripped_fields
from .models import (
    Incident,
    LogRecord,
    MetricPoint,
    ServiceId,
    Signal,
    TimeWindow,
    TraceSpan,
)
from .reader import Availability, LogQuery, MetricQuery, QueryResult, TraceQuery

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
_WindowRecord = TypeVar("_WindowRecord", MetricPoint, LogRecord, TraceSpan)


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


def copy_inventory_without_metadata(source: Path, target: Path) -> None:
    """Rewrite only the standard service identity columns and schema."""
    if source.is_symlink() or not source.is_file():
        raise ValueError(f"expected a local file: {source.name}")
    table = pq.read_table(source, columns=_IDENTITY.names)
    pq.write_table(pa.Table.from_arrays(table.columns, schema=_IDENTITY), target)


def copy_signal_without_content(source: Path, target: Path, signal: Signal) -> None:
    """Project a signal file to the standard schema while dropping content fields."""
    if source.is_symlink() or not source.is_file():
        raise ValueError(f"expected a local file: {source.name}")
    schema = _SIGNAL_SCHEMAS[signal]
    fields = stripped_fields(signal)
    removed = set(fields) | {"attributes_json"}
    columns = [name for name in schema.names if name not in removed]
    if signal is Signal.TRACES:
        columns.append("attributes_json")
    with (
        pq.ParquetFile(source) as original,
        pq.ParquetWriter(target, schema, compression="zstd") as writer,
    ):
        for batch in original.iter_batches(batch_size=16_384, columns=columns):
            arrays = {name: batch.column(name) for name in columns}
            attributes = (
                [
                    json.dumps(stripped_attributes(signal, json.loads(value or "{}")))
                    for value in arrays["attributes_json"].to_pylist()
                ]
                if signal is Signal.TRACES
                else ["{}"] * batch.num_rows
            )
            arrays["attributes_json"] = pa.array(attributes, type=_STRING)
            for name, value in fields.items():
                arrays[name] = pa.repeat(
                    pa.scalar(value, type=schema.field(name).type), batch.num_rows
                )
            writer.write_table(
                pa.Table.from_arrays(
                    [arrays[name] for name in schema.names], schema=schema
                )
            )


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


def export_bundle_window(
    source: Path,
    destination: Path,
    *,
    incident_id: str,
    window: TimeWindow,
    strip_content: bool = False,
) -> Path:
    """Export an incident window from a recorded telemetry bundle.

    As with live triage, a span must start inside the window and finish by its
    end. The inventory is derived from records observable in that window.
    """
    from .replay import ReplayReader

    reader = ReplayReader.from_bundle(source)
    incident = reader.incident
    if (
        window.start < incident.observation_start
        or window.end > incident.observation_end
    ):
        raise ValueError("incident window is outside the recorded telemetry interval")

    def records(
        signal: Signal, query: Callable[[int], QueryResult[_WindowRecord]]
    ) -> tuple[_WindowRecord, ...] | None:
        if signal not in incident.available_signals:
            return None
        parquet = source / f"{signal.value}.parquet"
        if parquet.is_symlink() or not parquet.is_file():
            raise ValueError(f"recorded signal file is missing: {signal.value}")
        with pq.ParquetFile(parquet) as stored:
            limit = max(1, stored.metadata.num_rows)
        result = query(limit)
        if result.status is Availability.UNAVAILABLE or result.truncated:
            raise ValueError(f"could not read the recorded window: {signal.value}")
        return (
            tuple(strip_record_content(record, signal) for record in result.records)
            if strip_content
            else result.records
        )

    metrics = records(
        Signal.METRICS,
        lambda limit: reader.query_metrics(MetricQuery(window=window, limit=limit)),
    )
    logs = records(
        Signal.LOGS,
        lambda limit: reader.search_logs(LogQuery(window=window, limit=limit)),
    )
    spans = records(
        Signal.TRACES,
        lambda limit: reader.get_traces(TraceQuery(window=window, limit=limit)),
    )
    traces = (
        tuple(span for span in spans if span.end <= window.end)
        if spans is not None
        else None
    )
    services = dict.fromkeys(
        record.service for stream in (metrics, logs, traces) for record in stream or ()
    )
    return write_incident_bundle(
        destination,
        incident=Incident(
            incident_id=incident_id,
            observation_start=window.start,
            observation_end=window.end,
            available_signals=incident.available_signals,
            source=incident.source,
            content_profile="strip-content"
            if strip_content
            else incident.content_profile,
        ),
        services=services,
        metrics=metrics,
        logs=logs,
        traces=traces,
    )
