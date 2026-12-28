"""Run offline RCA against an Incident Bundle."""

from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from ._windows import incident_windows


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
    reference_end: Annotated[
        str | None,
        typer.Option(
            help="ISO 8601 timestamp with offset ending the reference window."
        ),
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

    reference, incident = incident_windows(
        reader.incident, incident_at, reference_end=reference_end
    )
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
