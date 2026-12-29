"""Query a local incident bundle through DuckDB."""

import json
from collections.abc import Iterable, Mapping
from copy import copy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb

from .missing import MaskMode, sample_missing_cells
from .models import (
    Incident,
    LogRecord,
    MetricPoint,
    ServiceId,
    Signal,
    TimeWindow,
    TraceSpan,
)
from .reader import Availability, LogQuery, MetricQuery, QueryResult, Record, TraceQuery


class ReplayReader:
    """Static replay with an optional exclusive cutoff on event timestamps."""

    def __init__(
        self, directory: Path, incident: Incident, *, as_of: datetime | None = None
    ) -> None:
        self._directory = directory.resolve()
        self.incident = incident
        self._masked: dict[Signal, tuple[ServiceId, ...]] = {}
        self._dropped: frozenset[Signal] = frozenset()
        self._delays: dict[Signal, int] = {}
        self._service_count = 0
        if as_of is not None and as_of.utcoffset() is None:
            raise ValueError("as_of must be timezone-aware")
        self._as_of = (
            incident.observation_end if as_of is None else as_of.astimezone(UTC)
        )
        self._end = min(incident.observation_end, self._as_of)

    @classmethod
    def from_bundle(
        cls, directory: Path, *, as_of: datetime | None = None
    ) -> "ReplayReader":
        """Read the public manifest. Keep evaluator artifacts outside this directory."""
        manifest = directory / "manifest.json"
        if manifest.is_symlink():
            raise ValueError("bundle manifest must be a local file")
        return cls(
            directory, Incident.model_validate_json(manifest.read_bytes()), as_of=as_of
        )

    def with_missing_telemetry(
        self, *, seed: int, percent: int = 30, mode: MaskMode = MaskMode.CELLS
    ) -> "ReplayReader":
        """Create an independent variant using the same bundle and cutoff.

        An explicit request for a masked service and modality is unavailable.
        A cross-service query sees only unmasked rows. The service inventory
        remains visible in every variant.
        """
        inventory = self.get_services()
        if inventory.status is Availability.UNAVAILABLE:
            raise ValueError("service inventory is unavailable for masking")
        cells = sample_missing_cells(
            inventory.records,
            incident_id=self.incident.incident_id,
            seed=seed,
            percent=percent,
            mode=mode,
        )
        variant = copy(self)
        variant._service_count = len(set(inventory.records))
        variant._masked = {
            signal: tuple(
                service for service, cell_signal in cells if cell_signal is signal
            )
            for signal in Signal
        }
        return variant

    def with_dropped_signals(self, signals: Iterable[Signal]) -> "ReplayReader":
        """Disable whole modalities while preserving the inventory and cutoff."""
        variant = copy(self)
        variant._dropped = self._dropped.union(signals)
        return variant

    def with_delayed_telemetry(
        self, delay_seconds: Mapping[Signal, int]
    ) -> "ReplayReader":
        """Replace per-signal delays while preserving the mask, inventory and clock.

        A record arrives its configured delay after its event timestamp (span
        start for traces). Only arrivals strictly before as_of are visible.
        """
        delays = {}
        for signal, seconds in delay_seconds.items():
            if type(seconds) is not int or seconds < 0:
                raise ValueError("telemetry delays must be nonnegative integer seconds")
            delays[Signal(signal)] = seconds
        variant = copy(self)
        variant._delays = delays
        return variant

    def _visible_end(self, start: datetime, signal: Signal) -> datetime:
        delay = self._delays.get(signal, 0)
        if delay == 0 or start >= self._end:
            return self._end
        # Check the range before subtracting so large delays and UTC year 1
        # can yield an empty window without overflowing datetime.
        elapsed = self._as_of - start
        if delay > elapsed.days * 86_400 + elapsed.seconds:
            return start
        return min(self._end, self._as_of - timedelta(seconds=delay))

    def query_metrics(self, request: MetricQuery) -> QueryResult[MetricPoint]:
        return self._query(
            Signal.METRICS,
            QueryResult[MetricPoint],
            MetricPoint,
            request.window,
            request.service,
            request.limit,
            '"timestamp"',
            "name = ?",
            request.name,
        )

    def search_logs(self, request: LogQuery) -> QueryResult[LogRecord]:
        return self._query(
            Signal.LOGS,
            QueryResult[LogRecord],
            LogRecord,
            request.window,
            request.service,
            request.limit,
            '"timestamp"',
            "contains(body, ?)",
            request.contains,
        )

    def get_traces(self, request: TraceQuery) -> QueryResult[TraceSpan]:
        return self._query(
            Signal.TRACES,
            QueryResult[TraceSpan],
            TraceSpan,
            request.window,
            request.service,
            request.limit,
            '"start"',
            "trace_id = ?",
            request.trace_id,
        )

    def _query(
        self,
        signal: Signal,
        result_type: type[QueryResult[Record]],
        record_type: type[Record],
        window: TimeWindow,
        service: ServiceId | None,
        limit: int,
        time_column: str,
        predicate: str,
        value: str | None,
    ) -> QueryResult[Record]:
        path = self._directory / f"{signal.value}.parquet"
        masked = self._masked.get(signal, ())
        if (
            signal not in self.incident.available_signals
            or signal in self._dropped
            or service in masked
            or (service is None and masked and len(masked) == self._service_count)
            or path.is_symlink()
            or not path.is_file()
        ):
            return result_type(
                status=Availability.UNAVAILABLE, source=self.incident.source
            )
        start = max(window.start, self.incident.observation_start)
        end = min(window.end, self._visible_end(start, signal))
        if start >= end:
            return result_type(status=Availability.EMPTY, source=self.incident.source)

        clauses = [f"{time_column} >= ?", f"{time_column} < ?"]
        parameters: list[object] = [
            str(path),
            start.replace(tzinfo=None),
            end.replace(tzinfo=None),
        ]
        if service is not None:
            clauses += [
                'service."name" = ?',
                'service."namespace" IS NOT DISTINCT FROM ?',
                'service."environment" IS NOT DISTINCT FROM ?',
            ]
            parameters.extend([service.name, service.namespace, service.environment])
        elif masked:
            values = ", ".join(["(?, ?, ?)"] * len(masked))
            clauses.append(
                f"NOT EXISTS (SELECT 1 FROM (VALUES {values}) AS hidden(name, namespace, environment) "
                'WHERE telemetry.service."name" = hidden.name '
                'AND telemetry.service."namespace" IS NOT DISTINCT FROM hidden.namespace '
                'AND telemetry.service."environment" IS NOT DISTINCT FROM hidden.environment)'
            )
            for hidden in masked:
                parameters.extend([hidden.name, hidden.namespace, hidden.environment])
        if value is not None:
            clauses.append(predicate)
            parameters.append(value)
        parameters.append(limit + 1)
        columns = [
            f'"{name}"' for name in record_type.model_fields if name != "attributes"
        ]
        columns.append("attributes_json")
        sql = (
            f"SELECT {', '.join(columns)} FROM read_parquet(?) AS telemetry WHERE "
            + " AND ".join(clauses)
            + " ORDER BY ordinal LIMIT ?"
        )
        return self._read(result_type, record_type, sql, parameters, limit)

    def get_services(self) -> QueryResult[ServiceId]:
        path = self._directory / "services.parquet"
        if (
            not self.incident.available_signals
            or path.is_symlink()
            or not path.is_file()
        ):
            return QueryResult[ServiceId](
                status=Availability.UNAVAILABLE, source=self.incident.source
            )
        return self._read(
            QueryResult[ServiceId],
            ServiceId,
            'SELECT "name", "namespace", "environment" FROM read_parquet(?)',
            [str(path)],
        )

    def _read(
        self,
        result_type: type[QueryResult[Record]],
        record_type: type[Record],
        sql: str,
        parameters: list[object],
        limit: int | None = None,
    ) -> QueryResult[Record]:
        try:
            with duckdb.connect(
                config={
                    "threads": 1,
                    "autoload_known_extensions": False,
                    "autoinstall_known_extensions": False,
                }
            ) as conn:
                cursor = conn.execute(sql, parameters)
                columns = [column[0] for column in cursor.description]
                rows = cursor.fetchall()
        except (
            duckdb.IOException,
            duckdb.InvalidInputException,
            duckdb.BinderException,
        ):
            return result_type(
                status=Availability.UNAVAILABLE, source=self.incident.source
            )

        records = []
        for values in rows[:limit]:
            row = dict(zip(columns, values, strict=True))
            if "attributes_json" in row:
                row["attributes"] = json.loads(row.pop("attributes_json"))
                for key in ("timestamp", "start", "end"):
                    if isinstance(value := row.get(key), datetime):
                        row[key] = value.replace(tzinfo=UTC)
            records.append(record_type.model_validate(row))
        return result_type(
            status=Availability.OK if records else Availability.EMPTY,
            source=self.incident.source,
            records=tuple(records),
            truncated=limit is not None and len(rows) > limit,
        )
