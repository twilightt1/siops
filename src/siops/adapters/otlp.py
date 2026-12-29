"""Read a bounded incident snapshot from Collector OTLP JSON Lines exports."""

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import islice
from math import isfinite
from os import fstat
from pathlib import Path
from re import compile, escape
from stat import S_ISREG
from typing import Any, TypeVar

from pydantic import JsonValue

from siops.telemetry import (
    Availability,
    Incident,
    LogQuery,
    LogRecord,
    MetricPoint,
    MetricQuery,
    QueryResult,
    ServiceId,
    Signal,
    TimeWindow,
    TraceQuery,
    TraceSpan,
)
from siops.telemetry.content import strip_record_content
from siops.telemetry.reader import Record

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SOURCE = "otel-collector-file"
_MAX_FILE_BYTES = 64 * 1024 * 1024
_MAX_LINE_BYTES = 8 * 1024 * 1024
_MAX_SEGMENTS = 8
_SNAPSHOT_ATTEMPTS = 3
_Row = TypeVar("_Row", MetricPoint, LogRecord, TraceSpan)


class _SnapshotChanged(Exception):
    """Collector rotation changed a file selected for the snapshot."""


@dataclass(frozen=True)
class _Segment:
    path: Path
    identity: tuple[int, int]
    size: int


def _segment(path: Path) -> _Segment | None:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return None
    if not S_ISREG(metadata.st_mode):
        raise ValueError(f"expected a regular OTLP export: {path.name}")
    return _Segment(path, (metadata.st_dev, metadata.st_ino), metadata.st_size)


def _snapshot(path: Path) -> list[_Segment]:
    timestamp = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}-[0-9]{2}-[0-9]{2}\.[0-9]{3}"
    backup_name = compile(rf"{escape(path.stem)}-{timestamp}(?:-size)?\.jsonl")
    before = _segment(path)
    backups = []
    for backup in sorted(path.parent.glob(f"{path.stem}-*.jsonl")):
        if backup_name.fullmatch(backup.name) is None:
            continue
        segment = _segment(backup)
        if segment is None:
            raise _SnapshotChanged()
        backups.append(segment)
        if len(backups) > _MAX_SEGMENTS:
            raise ValueError(f"{path.name} exceeds the {_MAX_SEGMENTS}-segment limit")
    current = _segment(path)
    if (before.identity if before else None) != (current.identity if current else None):
        raise _SnapshotChanged()
    if current is not None:
        backups.append(current)
    if len(backups) > _MAX_SEGMENTS:
        raise ValueError(f"{path.name} exceeds the {_MAX_SEGMENTS}-segment limit")
    if len({segment.identity for segment in backups}) != len(backups):
        raise _SnapshotChanged()
    return backups


def _time(nanos: str | int) -> datetime:
    return _EPOCH + timedelta(microseconds=int(nanos) // 1_000)


def _value(value: dict[str, Any]) -> JsonValue:
    for kind, item in value.items():
        match kind:
            case "stringValue" | "bytesValue":
                if isinstance(item, str):
                    return item
                raise ValueError(f"{kind} must contain a string")
            case "boolValue":
                if isinstance(item, bool):
                    return item
                raise ValueError("boolValue must contain a boolean")
            case "intValue":
                return int(item)
            case "doubleValue":
                number = float(item)
                return number if isfinite(number) else str(number)
            case "arrayValue":
                return [_value(entry) for entry in item.get("values", [])]
            case "kvlistValue":
                return _attributes(item.get("values", []))
    return None


def _attributes(items: list[dict[str, Any]]) -> dict[str, JsonValue]:
    return {item["key"]: _value(item.get("value", {})) for item in items}


def _identity(resource: dict[str, Any]) -> ServiceId | None:
    attrs = _attributes(resource.get("attributes", []))
    name = attrs.get("service.name")
    if not isinstance(name, str) or not name.strip():
        return None
    namespace = attrs.get("service.namespace")
    environment = attrs.get("deployment.environment.name") or attrs.get(
        "deployment.environment"
    )
    return ServiceId(
        name=name,
        namespace=namespace
        if isinstance(namespace, str) and namespace.strip()
        else None,
        environment=environment
        if isinstance(environment, str) and environment.strip()
        else None,
    )


def _records(
    segment: _Segment, resources: str, scopes: str, records: str
) -> Iterator[tuple[ServiceId, dict[str, Any]]]:
    path = segment.path
    if segment.size > _MAX_FILE_BYTES:
        raise ValueError(f"{path.name} exceeds the 64 MiB snapshot limit")
    try:
        stream = path.open("rb")
    except FileNotFoundError as error:
        raise _SnapshotChanged() from error
    with stream as handle:
        metadata = fstat(handle.fileno())
        if (
            metadata.st_dev,
            metadata.st_ino,
        ) != segment.identity or metadata.st_size < segment.size:
            raise _SnapshotChanged()
        remaining = segment.size
        line_number = 0
        while remaining:
            line = handle.readline(min(remaining, _MAX_LINE_BYTES + 1))
            if not line:
                raise _SnapshotChanged()
            line_number += 1
            remaining -= len(line)
            if len(line) > _MAX_LINE_BYTES:
                raise ValueError(f"{path.name} exceeds the 8 MiB batch limit")
            if not line.endswith(b"\n"):
                break
            if not line.strip():
                continue
            try:
                batch = json.loads(line)
                for entry in batch[resources]:
                    service = _identity(entry.get("resource", {}))
                    if service is not None:
                        for scope in entry.get(scopes, []):
                            for record in scope.get(records, []):
                                yield service, record
            except (KeyError, TypeError, ValueError, AttributeError) as error:
                raise ValueError(
                    f"invalid {path.name} batch at line {line_number}"
                ) from error


def _metrics(segment: _Segment, window: TimeWindow) -> Iterator[MetricPoint]:
    for service, metric in _records(
        segment, "resourceMetrics", "scopeMetrics", "metrics"
    ):
        for kind in ("gauge", "sum", "histogram", "exponentialHistogram"):
            for point in metric.get(kind, {}).get("dataPoints", []):
                timestamp = _time(point["timeUnixNano"])
                if not window.contains(timestamp) or point.get("flags", 0) & 1:
                    continue
                name = metric["name"]
                value = point.get("asDouble", point.get("asInt"))
                if kind in {"histogram", "exponentialHistogram"}:
                    count = int(point.get("count", 0))
                    total = point.get("sum")
                    value = (
                        float(total) / count if count and total is not None else None
                    )
                    name += ".mean"
                if value is not None and isfinite(float(value)):
                    yield MetricPoint(
                        service=service,
                        source=_SOURCE,
                        timestamp=timestamp,
                        name=name,
                        value=float(value),
                        unit=metric.get("unit") or None,
                        attributes=_attributes(point.get("attributes", [])),
                    )


def _logs(segment: _Segment, window: TimeWindow) -> Iterator[LogRecord]:
    for service, log in _records(segment, "resourceLogs", "scopeLogs", "logRecords"):
        nanos = int(log.get("timeUnixNano") or 0) or int(
            log.get("observedTimeUnixNano") or 0
        )
        timestamp = _time(nanos)
        if not window.contains(timestamp):
            continue
        body = _value(log.get("body", {}))
        yield LogRecord(
            service=service,
            source=_SOURCE,
            timestamp=timestamp,
            body=body if isinstance(body, str) else json.dumps(body, sort_keys=True),
            severity_text=log.get("severityText") or None,
            trace_id=log.get("traceId") or None,
            span_id=log.get("spanId") or None,
            attributes=_attributes(log.get("attributes", [])),
        )


def _traces(
    segment: _Segment, window: TimeWindow, *, completed_within_window: bool = False
) -> Iterator[TraceSpan]:
    for service, span in _records(segment, "resourceSpans", "scopeSpans", "spans"):
        start = _time(span["startTimeUnixNano"])
        if not window.contains(start):
            continue
        end = _time(span["endTimeUnixNano"])
        if completed_within_window and end > window.end:
            continue
        attrs = _attributes(span.get("attributes", []))
        if span.get("status", {}).get("code") == 2:
            attrs["otel.status_code"] = "ERROR"
        yield TraceSpan(
            service=service,
            source=_SOURCE,
            start=start,
            end=end,
            name=span["name"],
            trace_id=span["traceId"],
            span_id=span["spanId"],
            parent_span_id=span.get("parentSpanId") or None,
            attributes=attrs,
        )


def _result(
    result_type: type[QueryResult[Record]],
    rows: Iterator[Record] | tuple[Record, ...] | None,
    limit: int | None = None,
) -> QueryResult[Record]:
    if rows is None:
        return result_type(status=Availability.UNAVAILABLE, source=_SOURCE)
    records = tuple(rows if limit is None else islice(rows, limit + 1))
    return result_type(
        status=Availability.OK if records else Availability.EMPTY,
        source=_SOURCE,
        records=records[:limit],
        truncated=limit is not None and len(records) > limit,
    )


class OTLPFileReader:
    """Normalized view of a Collector export clipped to the observation window."""

    def __init__(
        self,
        directory: Path,
        *,
        incident_id: str,
        window: TimeWindow,
        completed_spans_only: bool = False,
        strip_content: bool = False,
    ) -> None:
        self._metrics = _load(
            directory / "metrics.jsonl",
            window,
            _metrics,
            strip_signal=Signal.METRICS if strip_content else None,
        )
        self._logs = _load(
            directory / "logs.jsonl",
            window,
            _logs,
            strip_signal=Signal.LOGS if strip_content else None,
        )
        self._traces = _load(
            directory / "traces.jsonl",
            window,
            lambda path, window: _traces(
                path, window, completed_within_window=completed_spans_only
            ),
            strip_signal=Signal.TRACES if strip_content else None,
        )
        signals = tuple(
            signal
            for signal, data in (
                (Signal.METRICS, self._metrics),
                (Signal.LOGS, self._logs),
                (Signal.TRACES, self._traces),
            )
            if data is not None
        )
        self.incident = Incident(
            incident_id=incident_id,
            observation_start=window.start,
            observation_end=window.end,
            available_signals=signals,
            source=_SOURCE,
            content_profile="strip-content" if strip_content else None,
        )
        self._services = tuple(
            dict.fromkeys(
                record.service
                for stream in (self._metrics, self._logs, self._traces)
                for record in stream or ()
            )
        )

    def query_metrics(self, request: MetricQuery) -> QueryResult[MetricPoint]:
        rows = (
            None
            if self._metrics is None
            else (
                row
                for row in self._metrics
                if request.window.contains(row.timestamp)
                and (request.service is None or row.service == request.service)
                and (request.name is None or row.name == request.name)
            )
        )
        return _result(QueryResult[MetricPoint], rows, request.limit)

    def search_logs(self, request: LogQuery) -> QueryResult[LogRecord]:
        rows = (
            None
            if self._logs is None
            else (
                row
                for row in self._logs
                if request.window.contains(row.timestamp)
                and (request.service is None or row.service == request.service)
                and (request.contains is None or request.contains in row.body)
            )
        )
        return _result(QueryResult[LogRecord], rows, request.limit)

    def get_traces(self, request: TraceQuery) -> QueryResult[TraceSpan]:
        rows = (
            None
            if self._traces is None
            else (
                row
                for row in self._traces
                if request.window.contains(row.start)
                and (request.service is None or row.service == request.service)
                and (request.trace_id is None or row.trace_id == request.trace_id)
            )
        )
        return _result(QueryResult[TraceSpan], rows, request.limit)

    def get_services(self) -> QueryResult[ServiceId]:
        return _result(
            QueryResult[ServiceId],
            self._services if self.incident.available_signals else None,
        )

    def export_bundle(self, destination: Path) -> Path:
        from siops.telemetry.bundle import write_incident_bundle

        return write_incident_bundle(
            destination,
            incident=self.incident,
            services=self._services,
            metrics=self._metrics,
            logs=self._logs,
            traces=self._traces,
        )


def _load(
    path: Path,
    window: TimeWindow,
    records: Callable[[_Segment, TimeWindow], Iterator[_Row]],
    *,
    strip_signal: Signal | None = None,
) -> tuple[_Row, ...] | None:
    for _ in range(_SNAPSHOT_ATTEMPTS):
        try:
            segments = _snapshot(path)
            if not segments:
                return None
            rows: list[_Row] = []
            for segment in segments:
                try:
                    loaded = records(segment, window)
                    if strip_signal is None:
                        rows.extend(loaded)
                    else:
                        rows.extend(
                            strip_record_content(row, strip_signal) for row in loaded
                        )
                except (KeyError, TypeError, OverflowError, AttributeError) as error:
                    raise ValueError(
                        f"invalid telemetry record in {segment.path.name}"
                    ) from error
            return tuple(rows)
        except _SnapshotChanged:
            continue
    raise ValueError(f"{path.name} changed during capture; retry the snapshot")
