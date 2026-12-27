"""Command-line entry point for SentinelOps AI."""

from importlib.metadata import version
from typing import Annotated

import typer

app = typer.Typer(add_completion=False)


@app.command()
def main(
    ctx: typer.Context,
    show_version: Annotated[
        bool, typer.Option("--version", help="Show the installed SentinelOps version.")
    ] = False,
) -> None:
    """Inspect the SentinelOps AI installation."""
    if show_version:
        typer.echo(version("sentinelops-ai"))
        return
    typer.echo(ctx.get_help())
