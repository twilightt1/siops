"""Python extension point for selecting the next bounded telemetry query."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from siops.telemetry import ServiceId, Signal

from .tools import ToolCall


@dataclass(frozen=True, slots=True)
class QueryCell:
    service: ServiceId
    signal: Signal


@dataclass(frozen=True, slots=True)
class SchedulingContext:
    """Observations and available query cells for one investigation step."""

    incident_id: str
    remaining_cells: tuple[QueryCell, ...]
    calls: tuple[ToolCall, ...]
    scores: Mapping[ServiceId, float]
    remaining_queries: int


class QueryScheduler(Protocol):
    """Select a cell after initial exploration, or defer to the built-in policy."""

    @property
    def name(self) -> str: ...

    def choose(self, context: SchedulingContext) -> QueryCell | None: ...
