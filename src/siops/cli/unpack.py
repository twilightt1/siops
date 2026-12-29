"""Verify and unpack an exported SIOps incident archive."""

from pathlib import Path
from typing import Annotated

import typer

from siops.unpack import DEFAULT_MAX_UNPACK_BYTES, unpack_triage_run


def unpack_run(
    archive: Annotated[
        Path, typer.Argument(exists=True, dir_okay=False, readable=True)
    ],
    output: Annotated[Path, typer.Argument(help="New directory for the verified run.")],
    max_bytes: Annotated[
        int, typer.Option(min=1, help="Maximum total expanded archive bytes.")
    ] = DEFAULT_MAX_UNPACK_BYTES,
) -> None:
    """Check an incident ZIP and unpack its report, evidence, and replay bundles."""
    try:
        unpack_triage_run(archive, output, max_bytes=max_bytes)
    except (OSError, ValueError) as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(output)
