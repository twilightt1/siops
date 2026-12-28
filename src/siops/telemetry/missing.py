"""Evaluator-side sampling for deterministic missing-telemetry replay."""

from collections.abc import Iterable
from enum import StrEnum
from random import Random

from .models import ServiceId, Signal


class MaskMode(StrEnum):
    CELLS = "cells"
    SERVICE_CLUSTERED = "service-clustered"


def sample_missing_cells(
    services: Iterable[ServiceId],
    *,
    incident_id: str,
    seed: int,
    percent: int = 30,
    mode: MaskMode = MaskMode.CELLS,
) -> tuple[tuple[ServiceId, Signal], ...]:
    """Sample floor(percent × service–modality cells / 100) without replacement.

    The inventory includes the full service identity. All three modalities
    participate even if some cells already lack telemetry in the source.
    Service-clustered masks spend the same cell count on whole services
    first, then put any remaining cells on one other service.
    """
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    if type(percent) is not int or not 0 <= percent <= 100:
        raise ValueError("percent must be an integer between 0 and 100")
    inventory = sorted(
        set(services),
        key=lambda service: (
            service.name,
            service.namespace or "",
            service.environment or "",
        ),
    )
    mode = MaskMode(mode)
    count = percent * len(inventory) * len(Signal) // 100
    if mode is MaskMode.CELLS:
        cells = [(service, signal) for service in inventory for signal in Signal]
        return tuple(Random(f"mask:{seed}:{incident_id}").sample(cells, count))

    rng = Random(f"mask:service-clustered:{seed}:{incident_id}")
    full, remainder = divmod(count, len(Signal))
    selected = rng.sample(inventory, full + bool(remainder))
    clustered = [(service, signal) for service in selected[:full] for signal in Signal]
    if remainder:
        clustered.extend(
            (selected[-1], signal) for signal in rng.sample(list(Signal), remainder)
        )
    return tuple(clustered)
