"""Verify and unpack an exported SIOps incident archive."""

from pathlib import Path
from typing import Annotated

import typer

from siops.unpack import unpack_triage_run


def unpack_run(
    archive: Annotated[
        Path, typer.Argument(exists=True, dir_okay=False, readable=True)
    ],
    output: Annotated[Path, typer.Argument(help="New directory for the verified run.")],
) -> None:
    """Check an incident ZIP and unpack its report, evidence, and replay bundles."""
    try:
        unpack_triage_run(archive, output)
    except (OSError, ValueError) as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(output)
