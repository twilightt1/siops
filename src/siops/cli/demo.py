"""Run the offline demo from an installed wheel."""

from pathlib import Path
from typing import Annotated

import typer


def run_demo(
    output: Annotated[Path, typer.Argument(help="New directory for demo outputs.")],
) -> None:
    """Create and investigate a synthetic incident, then export it for replay."""
    try:
        from siops.demo import create_demo

        create_demo(output)
    except ModuleNotFoundError as error:
        if error.name not in {"duckdb", "pyarrow"}:
            raise
        raise typer.BadParameter("demo requires the SIOps[telemetry] extra") from error
    except (OSError, ValueError) as error:
        raise typer.BadParameter(str(error)) from error

    typer.echo(output / "report.html")
    typer.echo(output / "incident.zip")
