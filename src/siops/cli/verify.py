"""Verify the evidence in a saved triage or watch directory."""

from pathlib import Path
from typing import Annotated

import typer

from siops.verification import verify_triage_evidence


def verify_run(
    run: Annotated[Path, typer.Argument(exists=True, file_okay=False)],
) -> None:
    """Check a saved run's query artifacts and candidate citations."""
    try:
        result = verify_triage_evidence(run)
    except (OSError, ValueError) as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(result.model_dump_json(indent=2))
    if result.status == "failed":
        raise typer.Exit(code=1)
