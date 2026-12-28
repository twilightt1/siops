"""Parse service priority choices shared by the investigation commands."""

from typing import Annotated

import typer
from pydantic import ValidationError

from siops.agent.priorities import ServiceSelection
from siops.telemetry import ServiceId

PriorityOption = Annotated[
    list[str] | None,
    typer.Option(
        help="Unique service name or JSON service identity. Repeat in priority order."
    ),
]


def parse_service_priorities(values: list[str] | None) -> tuple[ServiceSelection, ...]:
    selections: list[ServiceSelection] = []
    for raw in values or ():
        value = raw.strip()
        if value.startswith("{"):
            try:
                selections.append(ServiceId.model_validate_json(value))
            except ValidationError as error:
                raise typer.BadParameter(
                    "Provide a unique service name or a valid JSON service identity.",
                    param_hint="--prioritize-service",
                ) from error
        elif value:
            selections.append(value)
        else:
            raise typer.BadParameter(
                "Provide a non-empty service name or a JSON service identity.",
                param_hint="--prioritize-service",
            )
    return tuple(selections)
