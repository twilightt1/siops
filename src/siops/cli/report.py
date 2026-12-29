"""Render a local triage run as a standalone HTML report."""

from pathlib import Path
from typing import Annotated

import typer


def report_triage(
    run: Annotated[Path, typer.Argument(exists=True, file_okay=False)],
    output: Annotated[Path, typer.Argument(help="Path to a new HTML file.")],
) -> None:
    """Open alert details, evidence verification and replay topology in a browser."""
    try:
        from siops.report import render_triage_report

        render_triage_report(run, output)
    except ModuleNotFoundError as error:
        if error.name != "duckdb":
            raise
        raise typer.BadParameter(
            "report requires the SIOps[telemetry] extra"
        ) from error
    except (OSError, ValueError) as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(output)
