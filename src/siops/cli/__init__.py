"""Command-line entry point for SIOps."""

from importlib.metadata import version
from typing import Annotated

import typer

from .agent import investigate_agent
from .inspect import inspect_bundle
from .investigate import investigate_bundle

app = typer.Typer(add_completion=False)
app.command("inspect")(inspect_bundle)
app.command("investigate")(investigate_bundle)
app.command("agent")(investigate_agent)


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    show_version: Annotated[
        bool, typer.Option("--version", help="Show the installed SIOps version.")
    ] = False,
) -> None:
    """SIOps telemetry tools."""
    if show_version:
        typer.echo(version("siops"))
        raise typer.Exit()
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
