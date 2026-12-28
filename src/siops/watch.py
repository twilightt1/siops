"""Watch a local append-only probe stream and publish incident updates."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from math import isfinite
from os import fstat
from pathlib import Path
from stat import S_ISREG
from time import monotonic, sleep
from typing import Literal

from siops.alerts import ProbeOutcome
from siops.telemetry.models import TelemetryModel, UtcTimestamp
from siops.triage import TriageEntry, TriageRun, TriageSession

_LINE_BYTES = 64 * 1024
_BATCH_LINES = 512


class WatchEvent(TelemetryModel):
    action: Literal["opened", "recovered", "finished"]
    emitted_at: UtcTimestamp
    entry: TriageEntry


def watch_probes(
    probes: Path,
    destination: Path,
    session: TriageSession,
    *,
    emit: Callable[[WatchEvent], None],
    settle: timedelta = timedelta(seconds=5),
    idle_timeout: float | None = None,
    poll_interval: float = 0.5,
) -> TriageRun:
    """Consume complete lines once. Publish a summary before each notification."""
    if (
        settle < timedelta(0)
        or not isfinite(poll_interval)
        or poll_interval <= 0
        or (
            idle_timeout is not None
            and (not isfinite(idle_timeout) or idle_timeout <= 0)
        )
    ):
        raise ValueError("invalid watch timing")
    initial = probes.lstat()
    if not S_ISREG(initial.st_mode):
        raise ValueError("probe path must be a regular file")
    destination.mkdir(exist_ok=False)
    summary = session.publish(destination)
    last_probe_at = monotonic()
    line_number = 0
    with probes.open("rb") as stream:
        opened = fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino) != (initial.st_dev, initial.st_ino):
            raise ValueError("probe file changed while being opened")
        while True:
            current = probes.lstat()
            if (
                not S_ISREG(current.st_mode)
                or (current.st_dev, current.st_ino) != (initial.st_dev, initial.st_ino)
                or current.st_size < stream.tell()
            ):
                raise ValueError("probe file was replaced or truncated")
            for _ in range(_BATCH_LINES):
                position = stream.tell()
                line = stream.readline(_LINE_BYTES + 1)
                if len(line) > _LINE_BYTES:
                    raise ValueError(f"probe line {line_number + 1} exceeds 64 KiB")
                if not line.endswith(b"\n"):
                    stream.seek(position)
                    break
                line_number += 1
                if not line.strip():
                    continue
                try:
                    outcome = ProbeOutcome.model_validate_json(line)
                except ValueError as error:
                    raise ValueError(f"invalid probe at line {line_number}") from error
                try:
                    change = session.observe(outcome)
                except ValueError as error:
                    raise ValueError(
                        f"invalid probe at line {line_number}: {error}"
                    ) from error
                last_probe_at = monotonic()
                if change:
                    action, entry = change
                    summary = session.publish(destination)
                    emit(
                        WatchEvent(
                            action=action, emitted_at=datetime.now(UTC), entry=entry
                        )
                    )
            for entry in session.investigate_ready(
                destination, settled_through=datetime.now(UTC) - settle
            ):
                summary = session.publish(destination)
                emit(
                    WatchEvent(
                        action="finished", emitted_at=datetime.now(UTC), entry=entry
                    )
                )
            if idle_timeout is not None and monotonic() - last_probe_at >= idle_timeout:
                return summary
            sleep(poll_interval)
