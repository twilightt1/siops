"""Detect and group an observed stream of HTTP probe outcomes."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated

from pydantic import Field

from siops.telemetry import ServiceId
from siops.telemetry.models import TelemetryModel, UtcTimestamp


class ProbeOutcome(TelemetryModel):
    """A completed HTTP probe. A null status denotes a transport failure."""

    observed_at: UtcTimestamp
    service: ServiceId
    status: Annotated[int, Field(strict=True, ge=100, le=599)] | None


class Alert(TelemetryModel):
    service: ServiceId
    first_failure_at: UtcTimestamp
    detected_at: UtcTimestamp
    recovered_at: UtcTimestamp | None = None


@dataclass
class _Streak:
    previous: datetime
    failures: int = 0
    successes: int = 0
    first_failure: datetime | None = None
    alert_index: int | None = None


class AlertDetector:
    """Incremental 5xx/transport streak detection with confirmed recovery."""

    def __init__(self, failures: int, recoveries: int, max_gap: timedelta) -> None:
        if failures < 1 or recoveries < 1 or max_gap <= timedelta(0):
            raise ValueError(
                "alert thresholds and the maximum probe gap must be positive"
            )
        self._failures = failures
        self._recoveries = recoveries
        self._max_gap = max_gap
        self._states: dict[ServiceId, _Streak] = {}
        self._alerts: list[Alert] = []
        self._previous: datetime | None = None

    @property
    def alerts(self) -> tuple[Alert, ...]:
        return tuple(self._alerts)

    def observe(self, outcome: ProbeOutcome) -> tuple[int, Alert] | None:
        """Consume one completion-ordered sample and return any changed alert."""
        stamp = outcome.observed_at
        if self._previous is not None and stamp < self._previous:
            raise ValueError("probe outcomes must be ordered by observed_at")
        state = self._states.get(outcome.service)
        if state is None:
            state = self._states[outcome.service] = _Streak(stamp)
        elif stamp == state.previous:
            raise ValueError("probe timestamps must increase within each monitor")
        self._previous = stamp
        if stamp - state.previous > self._max_gap:
            state.failures = state.successes = 0
        state.previous = stamp
        if outcome.status is None or outcome.status >= 500:
            state.successes = 0
            if state.alert_index is not None:
                return None
            if state.failures == 0:
                state.first_failure = stamp
            state.failures += 1
            if state.failures == self._failures and state.first_failure is not None:
                state.alert_index = len(self._alerts)
                alert = Alert(
                    service=outcome.service,
                    first_failure_at=state.first_failure,
                    detected_at=stamp,
                )
                self._alerts.append(alert)
                return state.alert_index, alert
        else:
            state.failures = 0
            if state.alert_index is None:
                return None
            state.successes += 1
            if state.successes == self._recoveries:
                index = state.alert_index
                alert = self._alerts[index].model_copy(update={"recovered_at": stamp})
                self._alerts[index] = alert
                state.alert_index = None
                return index, alert
        return None


def detect_alerts(
    outcomes: Iterable[ProbeOutcome],
    *,
    failures: int = 2,
    recoveries: int = 2,
    max_gap: timedelta = timedelta(seconds=10),
) -> tuple[Alert, ...]:
    """Group completion-ordered failures until observed recovery."""
    detector = AlertDetector(failures, recoveries, max_gap)
    for outcome in outcomes:
        detector.observe(outcome)
    return detector.alerts
