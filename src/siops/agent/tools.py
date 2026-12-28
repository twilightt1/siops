"""Query-scoped telemetry tools for a single investigation run."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from threading import Lock
from time import monotonic
from typing import Generic, Literal, TypeVar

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
    TelemetryReader,
    TimeWindow,
    TraceQuery,
    TraceSpan,
)
from siops.telemetry.reader import Record

from .evidence import EvidenceRef, EvidenceStore

Request = TypeVar("Request", MetricQuery, LogQuery, TraceQuery)
SignalRecord = TypeVar("SignalRecord", MetricPoint, LogRecord, TraceSpan)


class ToolBudgetExhausted(RuntimeError):
    """The investigation cannot admit or use another query result."""


class ToolExecutionError(RuntimeError):
    """A query or its evidence write failed."""


@dataclass(frozen=True)
class ToolCall:
    number: int
    signal: Signal
    service: ServiceId
    window: TimeWindow
    status: Availability | Literal["error"]
    evidence: EvidenceRef | None
    elapsed_seconds: float
    late: bool


@dataclass(frozen=True)
class Observation(Generic[Record]):
    result: QueryResult[Record]
    evidence: EvidenceRef


class InvestigationTools:
    """Bound a synchronous reader to one incident, public inventory and budget.

    A running reader call cannot be interrupted by this wrapper. Results
    finishing after the deadline are audited and withheld from the caller.
    """

    def __init__(
        self,
        reader: TelemetryReader,
        incident: Incident,
        inventory: Iterable[ServiceId],
        store: EvidenceStore,
        *,
        max_queries: int,
        timeout_seconds: float,
        max_records: int = 12_000,
        as_of: datetime | None = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if (
            max_queries < 0
            or max_records < 1
            or not isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise ValueError("invalid investigation budget")
        if as_of is not None and as_of.utcoffset() is None:
            raise ValueError("as_of must be timezone-aware")
        self._reader = reader
        self._incident = incident
        self._inventory = frozenset(inventory)
        self._store = store
        self._max_queries = max_queries
        self._max_records = max_records
        self._end = (
            incident.observation_end
            if as_of is None
            else min(as_of, incident.observation_end)
        )
        self._clock = clock
        self._deadline = clock() + timeout_seconds
        self._calls: list[ToolCall] = []
        self._lock = Lock()
        self._count = 0

    @property
    def incident_id(self) -> str:
        return self._incident.incident_id

    @property
    def calls(self) -> tuple[ToolCall, ...]:
        with self._lock:
            return tuple(sorted(self._calls, key=lambda call: call.number))

    @property
    def remaining_queries(self) -> int:
        with self._lock:
            return self._max_queries - self._count

    @property
    def remaining_seconds(self) -> float:
        return max(0.0, self._deadline - self._clock())

    def query_metrics(self, request: MetricQuery) -> Observation[MetricPoint]:
        return self._execute(Signal.METRICS, request, self._reader.query_metrics)

    def search_logs(self, request: LogQuery) -> Observation[LogRecord]:
        return self._execute(Signal.LOGS, request, self._reader.search_logs)

    def get_traces(self, request: TraceQuery) -> Observation[TraceSpan]:
        return self._execute(Signal.TRACES, request, self._reader.get_traces)

    def _execute(
        self,
        signal: Signal,
        request: Request,
        query: Callable[[Request], QueryResult[SignalRecord]],
    ) -> Observation[SignalRecord]:
        service = request.service
        window = request.window
        if service is None or service not in self._inventory:
            raise ValueError("query requires a service from the incident inventory")
        if window.start < self._incident.observation_start or window.end > self._end:
            raise ValueError("query window extends beyond the visible incident")
        if request.limit > self._max_records:
            raise ValueError("query record limit exceeds the tool cap")

        with self._lock:
            started = self._clock()
            if self._count >= self._max_queries or started >= self._deadline:
                raise ToolBudgetExhausted("query budget or deadline exhausted")
            self._count += 1
            number = self._count
        try:
            result = query(request)
            if len(result.records) > request.limit or any(
                point.service != service
                or not window.contains(
                    point.start if isinstance(point, TraceSpan) else point.timestamp
                )
                for point in result.records
            ):
                raise ValueError("telemetry response exceeds the admitted scope")
            evidence = self._store.save(
                incident_id=self._incident.incident_id,
                signal=signal,
                request=request,
                result=result,
            )
        except Exception:
            finished = self._clock()
            with self._lock:
                self._calls.append(
                    ToolCall(
                        number,
                        signal,
                        service,
                        window,
                        "error",
                        None,
                        finished - started,
                        finished > self._deadline,
                    )
                )
            raise ToolExecutionError(
                "telemetry query or evidence storage failed"
            ) from None

        finished = self._clock()
        late = finished > self._deadline
        with self._lock:
            self._calls.append(
                ToolCall(
                    number,
                    signal,
                    service,
                    window,
                    result.status,
                    evidence,
                    finished - started,
                    late,
                )
            )
        if late:
            raise ToolBudgetExhausted("telemetry query completed after the deadline")
        return Observation(result, evidence)
