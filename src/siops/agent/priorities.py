"""Resolve ordered operator hints against an observed service inventory."""

from collections.abc import Iterable, Sequence

from siops.telemetry import ServiceId

ServiceSelection = str | ServiceId


def resolve_priorities(
    selections: Sequence[ServiceSelection],
    inventory: Iterable[ServiceId],
    *,
    strict: bool = True,
) -> dict[ServiceId, float]:
    """Use unambiguous matches in order, with optional strict inventory validation."""
    services = set(inventory)
    priorities: dict[ServiceId, float] = {}
    for index, selection in enumerate(selections):
        if isinstance(selection, ServiceId):
            label = selection.model_dump_json(exclude_none=True)
            matches = {selection} & services
        else:
            label = selection
            matches = {service for service in services if service.name == selection}
        if len(matches) != 1:
            if not strict:
                continue
            if not matches:
                raise ValueError(
                    f"Service {label!r} is missing from the bundle inventory."
                )
            raise ValueError(
                f"Service {label!r} is ambiguous. Provide its full JSON service identity."
            )
        (service,) = matches
        if service in priorities:
            if strict:
                raise ValueError(f"Service {label!r} was supplied more than once.")
            continue
        priorities[service] = len(selections) - index
    return priorities
