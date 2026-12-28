"""Detect incidents from probe logs and launch audited local investigations."""

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Annotated

import typer

from siops.alerts import ProbeOutcome
from siops.triage import triage_probes


def _read_probes(path: Path) -> Iterator[ProbeOutcome]:
    with path.open("r", encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if line.strip():
                try:
                    yield ProbeOutcome.model_validate_json(line)
                except ValueError as error:
                    raise ValueError(f"invalid probe at line {number}") from error


def triage_capture(
    probes: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
    telemetry: Annotated[Path, typer.Argument(exists=True, file_okay=False)],
    output: Annotated[Path, typer.Argument(help="New directory for triage output.")],
    failures: Annotated[int, typer.Option(min=1)] = 2,
    recoveries: Annotated[int, typer.Option(min=1)] = 2,
    max_gap_seconds: Annotated[int, typer.Option(min=1)] = 10,
    window_seconds: Annotated[int, typer.Option(min=1)] = 30,
    queries: Annotated[int, typer.Option(min=1)] = 5,
    timeout: Annotated[float, typer.Option(min=0.01)] = 30,
) -> None:
    """Detect probe failure episodes and capture and investigate their telemetry."""
    try:
        result = triage_probes(
            _read_probes(probes),
            telemetry,
            output,
            failures=failures,
            recoveries=recoveries,
            max_gap=timedelta(seconds=max_gap_seconds),
            window=timedelta(seconds=window_seconds),
            max_queries=queries,
            timeout=timeout,
        )
    except ModuleNotFoundError as error:
        if error.name != "pyarrow":
            raise
        raise typer.BadParameter("triage requires the SIOps[lab] extra") from error
    except (OSError, ValueError) as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(result.model_dump_json(indent=2))
