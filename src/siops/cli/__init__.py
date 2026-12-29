"""Command-line entry point for SIOps."""

from importlib.metadata import version
from typing import Annotated

import typer

from .agent import investigate_agent
from .benchmark import app as benchmark_app
from .capture import capture_otlp
from .demo import run_demo
from .export import export_run
from .inspect import inspect_bundle
from .investigate import investigate_bundle
from .probe import record_http_probes
from .replay import replay_alert
from .report import report_triage
from .triage import triage_capture, watch_capture
from .unpack import unpack_run
from .verify import verify_run

app = typer.Typer()
app.add_typer(benchmark_app, name="benchmark")
app.command("demo")(run_demo)
app.command("inspect")(inspect_bundle)
app.command("investigate")(investigate_bundle)
app.command("agent")(investigate_agent)
app.command("capture")(capture_otlp)
app.command("triage")(triage_capture)
app.command("watch")(watch_capture)
app.command("probe")(record_http_probes)
app.command("report")(report_triage)
app.command("replay")(replay_alert)
app.command("verify")(verify_run)
app.command("export")(export_run)
app.command("unpack")(unpack_run)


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
