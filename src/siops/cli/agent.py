"""Run a bounded offline investigation with replayable evidence."""

from datetime import timedelta
from pathlib import Path
from typing import Annotated

import typer

from siops.agent.evidence import EvidenceStore
from siops.agent.investigation import Investigator, Policy
from siops.agent.tools import InvestigationTools
from siops.telemetry import Availability, TimeWindow


def investigate_agent(
    bundle: Annotated[Path, typer.Argument(help="Incident Bundle directory.")],
    evidence_dir: Annotated[
        Path, typer.Option(help="Directory to write evidence artifacts.")
    ],
    policy: Annotated[Policy, typer.Option()] = Policy.FIXED,
    queries: Annotated[int, typer.Option(min=0)] = 5,
    timeout: Annotated[float, typer.Option(min=0.01)] = 30,
    window_seconds: Annotated[int, typer.Option(min=1)] = 60,
    mask_seed: Annotated[
        int | None, typer.Option(help="Optional RFC-0001 30% mask seed.")
    ] = None,
) -> None:
    """Choose and audit telemetry queries without an LLM service."""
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
    inventory = reader.get_services()
    if inventory.status is Availability.UNAVAILABLE:
        typer.echo("Bundle service inventory is unavailable.", err=True)
        raise typer.Exit(code=1)
    if mask_seed is not None:
        reader = reader.with_missing_telemetry(seed=mask_seed)

    start, end = reader.incident.observation_start, reader.incident.observation_end
    middle = start + (end - start) / 2
    duration = timedelta(seconds=window_seconds)
    reference = TimeWindow(start=max(start, middle - duration), end=middle)
    incident = TimeWindow(start=middle, end=min(end, middle + duration))
    tools = InvestigationTools(
        reader,
        reader.incident,
        inventory.records,
        EvidenceStore(evidence_dir),
        max_queries=queries,
        timeout_seconds=timeout,
        as_of=incident.end,
    )
    result = Investigator(policy).run(
        tools, inventory.records, reference=reference, incident=incident
    )
    typer.echo(result.model_dump_json(indent=2))
