"""Read RCAEval RE2-OnlineBoutique and RE2/RE3-Sock Shop Parquet cases."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import islice
from math import isfinite
from pathlib import Path
from typing import cast

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.compute as pc  # type: ignore[import-untyped]
import pyarrow.dataset as ds  # type: ignore[import-untyped]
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
from siops.telemetry.bundle import write_incident_bundle
from siops.telemetry.reader import Record

_CASE_NAMES = {
    "re2-ob": re.compile(r"re2ob_([a-z0-9-]+)_([a-z]+)_([1-9][0-9]*)"),
    "re2-ss": re.compile(r"re2ss_([a-z0-9-]+)_([a-z]+)_([1-9][0-9]*)"),
    "re3-ss": re.compile(r"re3ss_([a-z0-9-]+)_(f[1-9][0-9]*)_([1-9][0-9]*)"),
}
_DATASET_NAMES = {
    "re2-ob": "RE2-OnlineBoutique",
    "re2-ss": "RE2-Sock Shop",
    "re3-ss": "RE3-Sock Shop",
}
_ALIASES = {"frontendservice": "frontend"}
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SECOND = timedelta(seconds=1)
_MICROSECOND = timedelta(microseconds=1)
_METRIC_NAMES = frozenset(
    {"cpu", "mem", "diskio", "socket", "workload", "error", "latency-50", "latency-90"}
)
_LOG_COLUMNS = ("timestamp", "container_name", "message")
_TRACE_COLUMNS = (
    "startTime",
    "duration",
    "serviceName",
    "traceID",
    "spanID",
    "parentSpanID",
    "operationName",
)
_TRACE_ATTRIBUTES = {
    "methodName": "rcaeval.method_name",
    "statusCode": "rcaeval.status_code",
}
_INTEGER_COLUMNS = {"time", "timestamp", "startTime", "duration"}


@dataclass(frozen=True, slots=True)
class RCAEvalCase:
    """Incident metadata and reader for agent-facing queries."""

    incident: Incident
    reader: _RCAEvalReader = field(repr=False)


@dataclass(frozen=True, slots=True)
class RCAEvalGroundTruth:
    """The evaluator-only label for an incident."""

    incident_id: str
    root_service: ServiceId
    fault_type: str
    repetition: int


def _case_match(directory: Path, incident_id: str, dataset: str) -> re.Match[str]:
    match = _CASE_NAMES[dataset].fullmatch(directory.name)
    if match is None:
        raise ValueError(
            f"expected an RCAEval {_DATASET_NAMES[dataset]} case directory"
        )
    if (
        not incident_id
        or incident_id != incident_id.strip()
        or directory.name in incident_id
    ):
        raise ValueError("supply a non-empty opaque incident ID")
    return match


def read_re2_ob_ground_truth(
    directory: Path, *, incident_id: str
) -> RCAEvalGroundTruth:
    """Decode the benchmark label separately, using the same opaque incident ID."""
    service, fault, repetition = _case_match(directory, incident_id, "re2-ob").groups()
    return RCAEvalGroundTruth(
        incident_id,
        ServiceId(name=_ALIASES.get(service, service)),
        fault,
        int(repetition),
    )


def read_re2_ss_ground_truth(
    directory: Path, *, incident_id: str
) -> RCAEvalGroundTruth:
    """Decode an RE2-Sock Shop label for the evaluator using the same opaque ID."""
    return _read_sock_shop_ground_truth(directory, incident_id, "re2-ss")


def read_re3_ss_ground_truth(
    directory: Path, *, incident_id: str
) -> RCAEvalGroundTruth:
    """Decode an RE3-Sock Shop label for the evaluator using the same opaque ID."""
    return _read_sock_shop_ground_truth(directory, incident_id, "re3-ss")


def _read_sock_shop_ground_truth(
    directory: Path, incident_id: str, dataset: str
) -> RCAEvalGroundTruth:
    service, fault, repetition = _case_match(directory, incident_id, dataset).groups()
    return RCAEvalGroundTruth(
        incident_id, ServiceId(name=service), fault, int(repetition)
    )


def load_re2_ob_case(
    directory: Path, *, incident_id: str, window_seconds: int = 600
) -> RCAEvalCase:
    """Open a local Parquet case around the benchmark's event marker.

    The caller supplies an opaque ID. Only the incident and query responses
    should be exposed to the agent. Keep the source directory on the evaluator
    side because its name encodes the benchmark label.
    """
    _case_match(directory, incident_id, "re2-ob")
    if window_seconds <= 0:
        raise ValueError("window_seconds must be positive")
    marker = int((directory / "inject_time.txt").read_text().strip())
    center = _EPOCH + marker * _SECOND
    extent = timedelta(seconds=window_seconds)
    window = TimeWindow(start=center - extent, end=center + extent)

    return _open_case(_source_files(directory), window, incident_id, "re2-ob")


def load_re2_ss_case(
    directory: Path, *, incident_id: str, window: TimeWindow | None = None
) -> RCAEvalCase:
    """Open an RE2-Sock Shop case with explicit or recorded metric bounds."""
    return _load_sock_shop_case(directory, incident_id, window, "re2-ss")


def load_re3_ss_case(
    directory: Path, *, incident_id: str, window: TimeWindow | None = None
) -> RCAEvalCase:
    """Open an RE3-Sock Shop case with explicit or recorded metric bounds."""
    return _load_sock_shop_case(directory, incident_id, window, "re3-ss")


def _load_sock_shop_case(
    directory: Path, incident_id: str, window: TimeWindow | None, dataset: str
) -> RCAEvalCase:
    _case_match(directory, incident_id, dataset)
    sources = _source_files(directory)
    if window is None:
        dataset_name = dataset.upper()
        metrics = sources.get(Signal.METRICS)
        if metrics is None:
            raise ValueError(
                f"{dataset_name} requires metrics or an explicit observation window"
            )
        if "time" not in metrics.schema.names:
            raise ValueError(f"invalid {dataset_name} metrics schema: missing time")
        if not pa.types.is_integer(metrics.schema.field("time").type):
            raise ValueError(f"invalid {dataset_name} metrics schema: time type")
        times = metrics.to_table(columns=["time"])["time"]
        bounds = pc.min_max(times).as_py()
        if bounds["min"] is None:
            raise ValueError(
                f"{dataset_name} metrics have no recorded observation bounds"
            )
        window = TimeWindow(
            start=_EPOCH + bounds["min"] * _SECOND,
            end=_EPOCH + (bounds["max"] + 1) * _SECOND,
        )
    return _open_case(sources, window, incident_id, dataset)


def _source_files(directory: Path) -> dict[Signal, ds.Dataset]:
    sources = {}
    for signal in Signal:
        path = directory / f"{signal.value}.parquet"
        if path.exists():
            sources[signal] = ds.dataset(path, format="parquet")

    return sources


def _open_case(
    sources: dict[Signal, ds.Dataset],
    window: TimeWindow,
    incident_id: str,
    dataset: str,
) -> RCAEvalCase:
    reader = _RCAEvalReader(sources, window, dataset)
    incident = Incident(
        incident_id=incident_id,
        observation_start=window.start,
        observation_end=window.end,
        available_signals=tuple(sources),
        source=reader.source,
    )
    return RCAEvalCase(incident, reader)


def export_re2_ob_bundle(
    source: Path, destination: Path, *, incident_id: str, window_seconds: int = 600
) -> Path:
    """Export one case through the adapter's normalized record streams."""
    case = load_re2_ob_case(
        source, incident_id=incident_id, window_seconds=window_seconds
    )
    return case.reader._write_bundle(destination, case.incident)


def export_re2_ss_bundle(
    source: Path,
    destination: Path,
    *,
    incident_id: str,
    window: TimeWindow | None = None,
) -> Path:
    """Export RE2-Sock Shop metrics and optional signals under an opaque ID."""
    case = load_re2_ss_case(source, incident_id=incident_id, window=window)
    return case.reader._write_bundle(destination, case.incident)


def export_re3_ss_bundle(
    source: Path,
    destination: Path,
    *,
    incident_id: str,
    window: TimeWindow | None = None,
) -> Path:
    """Export RE3-Sock Shop metrics and optional signals under an opaque ID."""
    case = load_re3_ss_case(source, incident_id=incident_id, window=window)
    return case.reader._write_bundle(destination, case.incident)


def _time_filter(
    requested: TimeWindow, observation: TimeWindow, column: str, unit: timedelta
) -> ds.Expression:
    start = max(requested.start, observation.start)
    end = min(requested.end, observation.end)
    # The integer ticks at or after each boundary preserve [start, end),
    # including requests whose boundaries lie between two source ticks.
    first = -((_EPOCH - start) // unit)
    stop = -((_EPOCH - end) // unit)
    return (ds.field(column) >= first) & (ds.field(column) < stop)


def _service_filter(
    column: str, service: ServiceId | None, aliases: dict[str, str]
) -> ds.Expression:
    if service is None:
        return ds.scalar(True)
    if (
        service.namespace is not None
        or service.environment is not None
        or service.name in aliases
    ):
        return ds.scalar(False)
    names = [
        service.name,
        *(alias for alias, canonical in aliases.items() if canonical == service.name),
    ]
    return ds.field(column).isin(names)


def _rows(
    source: ds.Dataset, columns: Iterable[str], predicate: ds.Expression
) -> Iterator[dict[str, object]]:
    for batch in source.to_batches(
        columns=list(columns), filter=predicate, batch_size=4096, use_threads=False
    ):
        yield from cast(list[dict[str, object]], batch.to_pylist())


def _result(
    result_type: type[QueryResult[Record]],
    rows: Iterable[Record] | None,
    source: str,
    limit: int | None = None,
) -> QueryResult[Record]:
    if rows is None:
        return result_type(status=Availability.UNAVAILABLE, source=source)
    try:
        records = tuple(rows if limit is None else islice(rows, limit + 1))
    except (OSError, pa.ArrowInvalid):
        return result_type(status=Availability.UNAVAILABLE, source=source)
    return result_type(
        status=Availability.OK if records else Availability.EMPTY,
        source=source,
        records=records[:limit],
        truncated=limit is not None and len(records) > limit,
    )


class _RCAEvalReader:
    def __init__(
        self, sources: dict[Signal, ds.Dataset], observation: TimeWindow, dataset: str
    ) -> None:
        self._sources = sources
        self._observation = observation
        self.source = f"rcaeval/{dataset}"
        self._aliases = _ALIASES if dataset == "re2-ob" else {}
        dataset_name = dataset.upper()
        self._metric_columns: dict[str, tuple[ServiceId, str]] = {}
        for signal, required in (
            (Signal.METRICS, ("time",)),
            (Signal.LOGS, _LOG_COLUMNS),
            (Signal.TRACES, _TRACE_COLUMNS),
        ):
            if signal not in sources:
                continue
            schema = sources[signal].schema
            for name in required:
                if name not in schema.names:
                    raise ValueError(
                        f"invalid {dataset_name} {signal.value} schema: missing {name}"
                    )
                kind = schema.field(name).type
                if name in _INTEGER_COLUMNS:
                    valid = pa.types.is_integer(kind)
                else:
                    valid = pa.types.is_string(kind) or pa.types.is_large_string(kind)
                    valid |= name == "parentSpanID" and pa.types.is_null(kind)
                if not valid:
                    raise ValueError(
                        f"invalid {dataset_name} {signal.value} schema: {name} type"
                    )

        metrics = sources.get(Signal.METRICS)
        if metrics is None:
            return
        for column in metrics.schema:
            service, _, name = column.name.partition("_")
            if name not in _METRIC_NAMES:
                continue
            if not service or not (
                pa.types.is_floating(column.type) or pa.types.is_integer(column.type)
            ):
                raise ValueError(f"invalid {dataset_name} metric column")
            self._metric_columns[column.name] = (self._service(service), name)

    def _service(self, name: str) -> ServiceId:
        return ServiceId(name=self._aliases.get(name, name))

    def _write_bundle(self, destination: Path, incident: Incident) -> Path:
        metrics = self._sources.get(Signal.METRICS)
        logs = self._sources.get(Signal.LOGS)
        traces = self._sources.get(Signal.TRACES)
        return write_incident_bundle(
            destination,
            incident=incident,
            services=self._services(),
            metrics=None
            if metrics is None
            else self._metric_records(metrics, MetricQuery(window=self._observation)),
            logs=None
            if logs is None
            else self._log_records(logs, LogQuery(window=self._observation)),
            traces=None
            if traces is None
            else self._trace_records(traces, TraceQuery(window=self._observation)),
        )

    def query_metrics(self, request: MetricQuery) -> QueryResult[MetricPoint]:
        source = self._sources.get(Signal.METRICS)
        rows = None if source is None else self._metric_records(source, request)
        return _result(QueryResult[MetricPoint], rows, self.source, request.limit)

    def _metric_records(
        self, source: ds.Dataset, request: MetricQuery
    ) -> Iterator[MetricPoint]:
        metadata = {
            column: (service, name)
            for column, (service, name) in self._metric_columns.items()
            if (request.service is None or request.service == service)
            and (request.name is None or request.name == name)
        }
        if not metadata:
            return
        predicate = _time_filter(request.window, self._observation, "time", _SECOND)
        for row in _rows(source, ("time", *metadata), predicate):
            timestamp = _EPOCH + cast(int, row["time"]) * _SECOND
            for column, (service, name) in metadata.items():
                value = cast(int | float | None, row[column])
                if value is not None and isfinite(value):
                    yield MetricPoint(
                        service=service,
                        source=self.source,
                        timestamp=timestamp,
                        name=name,
                        value=value,
                    )

    def search_logs(self, request: LogQuery) -> QueryResult[LogRecord]:
        source = self._sources.get(Signal.LOGS)
        rows = None if source is None else self._log_records(source, request)
        return _result(QueryResult[LogRecord], rows, self.source, request.limit)

    def _log_records(
        self, source: ds.Dataset, request: LogQuery
    ) -> Iterator[LogRecord]:
        predicate = _time_filter(
            request.window, self._observation, "timestamp", _SECOND
        )
        predicate &= _service_filter("container_name", request.service, self._aliases)
        if request.contains is not None:
            predicate &= pc.match_substring(
                ds.field("message"), pattern=request.contains
            )
        for row in _rows(source, _LOG_COLUMNS, predicate):
            message = cast(str | None, row["message"])
            yield LogRecord(
                service=self._service(cast(str, row["container_name"])),
                source=self.source,
                timestamp=_EPOCH + cast(int, row["timestamp"]) * _SECOND,
                body=message if message is not None else "",
                attributes={"rcaeval.message_missing": True} if message is None else {},
            )

    def get_traces(self, request: TraceQuery) -> QueryResult[TraceSpan]:
        source = self._sources.get(Signal.TRACES)
        rows = None if source is None else self._trace_records(source, request)
        return _result(QueryResult[TraceSpan], rows, self.source, request.limit)

    def _trace_records(
        self, source: ds.Dataset, request: TraceQuery
    ) -> Iterator[TraceSpan]:
        predicate = _time_filter(
            request.window, self._observation, "startTime", _MICROSECOND
        )
        predicate &= _service_filter("serviceName", request.service, self._aliases)
        if request.trace_id is not None:
            predicate &= ds.field("traceID") == request.trace_id
        extra = tuple(name for name in _TRACE_ATTRIBUTES if name in source.schema.names)
        for row in _rows(source, (*_TRACE_COLUMNS, *extra), predicate):
            start = _EPOCH + cast(int, row["startTime"]) * _MICROSECOND
            end = start + cast(int, row["duration"]) * _MICROSECOND
            attributes: dict[str, JsonValue] = {
                _TRACE_ATTRIBUTES[name]: cast(str | int, row[name])
                for name in extra
                if row[name] is not None
            }
            yield TraceSpan(
                service=self._service(cast(str, row["serviceName"])),
                source=self.source,
                trace_id=cast(str, row["traceID"]),
                span_id=cast(str, row["spanID"]),
                parent_span_id=cast(str | None, row["parentSpanID"]),
                name=cast(str, row["operationName"]),
                start=start,
                end=end,
                attributes=attributes,
            )

    def get_services(self) -> QueryResult[ServiceId]:
        return _result(
            QueryResult[ServiceId],
            self._services() if self._sources else None,
            self.source,
        )

    def _services(self) -> Iterator[ServiceId]:
        names = {service.name for service, _ in self._metric_columns.values()}
        for signal, service_column, time_column, unit in (
            (Signal.LOGS, "container_name", "timestamp", _SECOND),
            (Signal.TRACES, "serviceName", "startTime", _MICROSECOND),
        ):
            source = self._sources.get(signal)
            if source is not None:
                predicate = _time_filter(
                    self._observation, self._observation, time_column, unit
                )
                table = source.to_table(columns=[service_column], filter=predicate)
                names.update(
                    self._aliases.get(name, name)
                    for name in cast(
                        list[str | None], table[service_column].unique().to_pylist()
                    )
                    if name is not None
                )
        yield from (ServiceId(name=name) for name in sorted(names))
