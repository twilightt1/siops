"""Run offline RCA against an Incident Bundle."""

from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from pydantic import TypeAdapter

from siops.telemetry import TimeWindow
from siops.telemetry.models import UtcTimestamp


class DetectorChoice(StrEnum):
    ROBUST = "robust"
    ISOLATION_FOREST = "isolation-forest"


class RankerChoice(StrEnum):
    ANOMALY = "anomaly"
    GRAPH = "graph"
    TEMPORAL = "temporal"


def investigate_bundle(
    bundle: Annotated[Path, typer.Argument(help="Incident Bundle directory.")],
    detector: Annotated[DetectorChoice, typer.Option()] = DetectorChoice.ROBUST,
    ranker: Annotated[RankerChoice, typer.Option()] = RankerChoice.ANOMALY,
    incident_at: Annotated[
        str | None,
        typer.Option(help="ISO 8601 timestamp. Defaults to the snapshot midpoint."),
    ] = None,
) -> None:
    """Rank possible root causes from local telemetry and emit JSON evidence."""
    try:
        from siops.rca import (
            AnomalyRanker,
            GraphRanker,
            IsolationForestDetector,
            RCAEngine,
            RobustDetector,
            TemporalRanker,
        )
        from siops.rca.rankers import Ranker
        from siops.telemetry.replay import ReplayReader
    except ModuleNotFoundError as error:
        if error.name not in {"duckdb", "pyarrow"}:
            raise
        typer.echo(
            "Install SIOps with the lab extra to investigate a bundle.", err=True
        )
        raise typer.Exit(code=1) from None

    try:
        reader = ReplayReader.from_bundle(bundle)
    except (OSError, ValueError):
        typer.echo(
            "Expected an Incident Bundle with a valid public manifest.", err=True
        )
        raise typer.Exit(code=1) from None

    start, end = reader.incident.observation_start, reader.incident.observation_end
    try:
        middle: datetime = (
            start + (end - start) / 2
            if incident_at is None
            else TypeAdapter[datetime](UtcTimestamp).validate_python(incident_at)
        )
        reference = TimeWindow(start=start, end=middle)
        incident = TimeWindow(start=middle, end=end)
    except ValueError:
        typer.echo(
            "Incident time must have a timezone and fall inside the observation window.",
            err=True,
        )
        raise typer.Exit(code=2) from None

    model = (
        IsolationForestDetector()
        if detector is DetectorChoice.ISOLATION_FOREST
        else RobustDetector()
    )
    rankers: dict[RankerChoice, Ranker] = {
        RankerChoice.ANOMALY: AnomalyRanker(),
        RankerChoice.GRAPH: GraphRanker(),
        RankerChoice.TEMPORAL: TemporalRanker(),
    }
    result = RCAEngine(model, rankers[ranker]).investigate(
        reader, reference=reference, incident=incident
    )
    typer.echo(result.model_dump_json(indent=2))
