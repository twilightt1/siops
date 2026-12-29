"""Run offline RCA against an Incident Bundle."""

from pathlib import Path
from typing import Annotated

import typer

from siops.rca.engine import DetectorChoice, RankerChoice, make_engine

from ._windows import incident_windows


def investigate_bundle(
    bundle: Annotated[Path, typer.Argument(help="Incident Bundle directory.")],
    detector: Annotated[DetectorChoice, typer.Option()] = DetectorChoice.ROBUST,
    ranker: Annotated[RankerChoice, typer.Option()] = RankerChoice.ANOMALY,
    incident_at: Annotated[
        str | None,
        typer.Option(help="ISO 8601 timestamp. Defaults to the snapshot midpoint."),
    ] = None,
    reference_end: Annotated[
        str | None,
        typer.Option(
            help="ISO 8601 timestamp with offset ending the reference window."
        ),
    ] = None,
) -> None:
    """Rank possible root causes from local telemetry and emit JSON evidence."""
    try:
        from siops.telemetry.replay import ReplayReader
    except ModuleNotFoundError as error:
        if error.name not in {"duckdb", "pyarrow"}:
            raise
        typer.echo(
            "Install SIOps with the telemetry extra to investigate a bundle.", err=True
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
        reader.incident, incident_at, reference_end=reference_end
    )
    try:
        result = make_engine(detector, ranker).investigate(
            reader, reference=reference, incident=incident
        )
    except ModuleNotFoundError as error:
        if error.name != "sklearn":
            raise
        typer.echo("Install SIOps[lab] to use Isolation Forest.", err=True)
        raise typer.Exit(1) from None
    typer.echo(result.model_dump_json(indent=2))
