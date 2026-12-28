"""Run a bounded offline investigation with replayable evidence."""

from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from siops.agent.evidence import EvidenceStore
from siops.agent.investigation import Investigator, Policy
from siops.agent.tools import InvestigationTools
from siops.telemetry import Availability, ServiceId

from ._windows import incident_windows


class ReasonerChoice(StrEnum):
    DETERMINISTIC = "deterministic"
    LLM_ONLY = "llm-only"
    HYBRID = "hybrid"


def _service_priorities(
    selections: list[str] | None, inventory: tuple[ServiceId, ...]
) -> dict[ServiceId, float]:
    values = selections or []
    priorities: dict[ServiceId, float] = {}
    for index, raw in enumerate(values):
        value = raw.strip()
        if value.startswith("{"):
            try:
                identity = ServiceId.model_validate_json(value)
            except ValidationError as error:
                raise typer.BadParameter(
                    "Provide a unique service name or a valid JSON service identity.",
                    param_hint="--prioritize-service",
                ) from error
            matches = {service for service in inventory if service == identity}
        else:
            matches = {service for service in inventory if service.name == value}
        if not matches:
            raise typer.BadParameter(
                f"Service {value!r} is missing from the bundle inventory.",
                param_hint="--prioritize-service",
            )
        if len(matches) > 1:
            raise typer.BadParameter(
                f"Service {value!r} is ambiguous. Provide its full JSON service identity.",
                param_hint="--prioritize-service",
            )
        (service,) = matches
        if service in priorities:
            raise typer.BadParameter(
                f"Service {value!r} was supplied more than once.",
                param_hint="--prioritize-service",
            )
        priorities[service] = len(values) - index
    return priorities


def investigate_agent(
    bundle: Annotated[Path, typer.Argument(help="Incident Bundle directory.")],
    evidence_dir: Annotated[
        Path, typer.Option(help="Directory to write evidence artifacts.")
    ],
    policy: Annotated[Policy, typer.Option()] = Policy.FIXED,
    queries: Annotated[int, typer.Option(min=0)] = 5,
    timeout: Annotated[float, typer.Option(min=0.01)] = 30,
    window_seconds: Annotated[int, typer.Option(min=1)] = 60,
    incident_at: Annotated[
        str | None,
        typer.Option(
            help="ISO 8601 timestamp with offset. Defaults to the bundle midpoint."
        ),
    ] = None,
    mask_seed: Annotated[
        int | None, typer.Option(help="Optional RFC-0001 30% mask seed.")
    ] = None,
    reasoner: Annotated[ReasonerChoice, typer.Option()] = ReasonerChoice.DETERMINISTIC,
    model: Annotated[
        str | None, typer.Option(help="Installed local Ollama model.")
    ] = None,
    model_tokens: Annotated[int, typer.Option(min=512)] = 4096,
    preserve_metric_attributes: Annotated[
        bool, typer.Option(help="Score each set of metric attributes separately.")
    ] = False,
    reference_end: Annotated[
        str | None,
        typer.Option(
            help="ISO 8601 timestamp with offset ending the reference window."
        ),
    ] = None,
    prioritize_service: Annotated[
        list[str] | None,
        typer.Option(
            help="Unique service name or JSON service identity. Repeat in priority order."
        ),
    ] = None,
) -> None:
    """Choose and audit telemetry queries, with optional local model reasoning."""
    try:
        from siops.telemetry.replay import ReplayReader
    except ModuleNotFoundError as error:
        if error.name != "duckdb":
            raise
        typer.echo(
            "Install SIOps with the lab extra to run an investigation.", err=True
        )
        raise typer.Exit(code=1) from None

    try:
        reader = ReplayReader.from_bundle(bundle)
    except (OSError, ValueError):
        typer.echo(
            "Expected an Incident Bundle with a valid public manifest.", err=True
        )
        raise typer.Exit(code=1) from None
    reference, incident = incident_windows(
        reader.incident, incident_at, window_seconds, reference_end=reference_end
    )
    inventory = reader.get_services()
    if inventory.status is Availability.UNAVAILABLE:
        typer.echo("Bundle service inventory is unavailable.", err=True)
        raise typer.Exit(code=1)
    priorities = _service_priorities(prioritize_service, inventory.records)
    if mask_seed is not None:
        reader = reader.with_missing_telemetry(seed=mask_seed)

    store = EvidenceStore(evidence_dir)
    tools = InvestigationTools(
        reader,
        reader.incident,
        inventory.records,
        store,
        max_queries=queries,
        timeout_seconds=timeout,
        as_of=incident.end,
    )
    if reasoner is ReasonerChoice.DETERMINISTIC:
        report = Investigator(
            policy, preserve_metric_attributes=preserve_metric_attributes
        ).run(
            tools,
            inventory.records,
            reference=reference,
            incident=incident,
            priorities=priorities,
        )
        typer.echo(report.model_dump_json(indent=2))
        return
    if not model:
        raise typer.BadParameter("--model is required for a local model reasoner")
    try:
        from siops.agent.reasoning import OllamaReasoner, ReasoningMode
        from siops.agent.workflow import InvestigationWorkflow
    except ModuleNotFoundError as error:
        if error.name not in {"langgraph", "langsmith"}:
            raise
        typer.echo(
            "Install SIOps with the agent extra for the LangGraph workflow.", err=True
        )
        raise typer.Exit(code=1) from None
    try:
        local = OllamaReasoner(model)
    except ValueError as error:
        raise typer.BadParameter(str(error)) from None
    result = InvestigationWorkflow(
        local,
        mode=ReasoningMode(reasoner.value),
        policy=policy,
        preserve_metric_attributes=preserve_metric_attributes,
        max_tokens=model_tokens,
    ).run(
        tools,
        store,
        inventory.records,
        reference=reference,
        incident=incident,
        priorities=priorities,
    )
    typer.echo(result.model_dump_json(indent=2))
