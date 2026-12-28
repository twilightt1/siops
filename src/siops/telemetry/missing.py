"""Evaluator-side sampling for deterministic missing-telemetry replay."""

from collections.abc import Iterable
from random import Random

from .models import ServiceId, Signal


def sample_missing_cells(
    services: Iterable[ServiceId], *, incident_id: str, seed: int, percent: int = 30
) -> tuple[tuple[ServiceId, Signal], ...]:
    """Sample floor(percent × service–modality cells / 100) without replacement.

    The inventory includes the full service identity. All three modalities
    participate even if some cells already lack telemetry in the source.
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
    cells = [(service, signal) for service in inventory for signal in Signal]
    return tuple(
        Random(f"mask:{seed}:{incident_id}").sample(cells, percent * len(cells) // 100)
    )
