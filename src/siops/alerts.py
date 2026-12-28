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


def detect_alerts(
    outcomes: Iterable[ProbeOutcome],
    *,
    failures: int = 2,
    recoveries: int = 2,
    max_gap: timedelta = timedelta(seconds=10),
) -> tuple[Alert, ...]:
    """Group a run of 5xx/transport failures until a confirmed recovery.

    Order is completion time. Equal timestamps are allowed across monitors.
    Missing observations break streaks. An open alert needs observed success
    before it can recover, even when probes stop.
    """
    if failures < 1 or recoveries < 1 or max_gap <= timedelta(0):
        raise ValueError("alert thresholds and the maximum probe gap must be positive")

    states: dict[ServiceId, _Streak] = {}
    alerts: list[Alert] = []
    previous: datetime | None = None
    for outcome in outcomes:
        stamp = outcome.observed_at
        if previous is not None and stamp < previous:
            raise ValueError("probe outcomes must be ordered by observed_at")
        previous = stamp
        state = states.get(outcome.service)
        if state is None:
            state = states[outcome.service] = _Streak(stamp)
        elif stamp == state.previous:
            raise ValueError("probe timestamps must increase within each monitor")
        if stamp - state.previous > max_gap:
            state.failures = state.successes = 0
        state.previous = stamp
        if outcome.status is None or outcome.status >= 500:
            state.successes = 0
            if state.alert_index is not None:
                continue
            if state.failures == 0:
                state.first_failure = stamp
            state.failures += 1
            if state.failures == failures and state.first_failure is not None:
                state.alert_index = len(alerts)
                alerts.append(
                    Alert(
                        service=outcome.service,
                        first_failure_at=state.first_failure,
                        detected_at=stamp,
                    )
                )
        else:
            state.failures = 0
            if state.alert_index is None:
                continue
            state.successes += 1
            if state.successes == recoveries:
                active = alerts[state.alert_index]
                alerts[state.alert_index] = active.model_copy(
                    update={"recovered_at": stamp}
                )
                state.alert_index = None
    return tuple(alerts)
