"""Python extension point for selecting the next bounded telemetry query."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import Protocol

from siops.telemetry import ServiceId, Signal, TimeWindow

from .tools import ToolCall


@dataclass(frozen=True, slots=True)
class QueryCell:
    service: ServiceId
    signal: Signal


@dataclass(frozen=True, slots=True)
class QueryObservation:
    """Counts and latest event timestamp of one admitted response."""

    records: int
    reference_records: int
    incident_records: int
    latest_at: datetime | None
    truncated: bool


@dataclass(frozen=True, slots=True)
class SchedulingContext:
    """Observations and available query cells for one investigation step."""

    incident_id: str
    remaining_cells: tuple[QueryCell, ...]
    calls: tuple[ToolCall, ...]
    scores: Mapping[ServiceId, float]
    remaining_queries: int
    observations: Mapping[QueryCell, QueryObservation] = field(
        default_factory=lambda: MappingProxyType({})
    )
    reference: TimeWindow | None = None
    incident: TimeWindow | None = None


class QueryScheduler(Protocol):
    """Select a cell after initial exploration, or defer to the built-in policy."""

    @property
    def name(self) -> str: ...

    def choose(self, context: SchedulingContext) -> QueryCell | None: ...
