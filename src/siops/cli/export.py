"""Package a saved triage run as a local ZIP archive."""

from pathlib import Path
from typing import Annotated

import typer


def export_run(
    run: Annotated[Path, typer.Argument(exists=True, file_okay=False)],
    output: Annotated[Path, typer.Argument(help="Path to a new ZIP file.")],
    strip_content: Annotated[
        bool,
        typer.Option(
            help="Remove log bodies, span names, query log filters and most attributes."
        ),
    ] = False,
) -> None:
    """Package the report, query evidence and replay bundles for a saved run."""
    try:
        from siops.export import export_triage_run

        export_triage_run(run, output, strip_content=strip_content)
    except ModuleNotFoundError as error:
        if error.name not in {"duckdb", "pyarrow"}:
            raise
        raise typer.BadParameter(
            "export requires the SIOps[telemetry] extra"
        ) from error
    except (OSError, ValueError) as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(output)
