"""Replay one alert from a triage run or an extracted export."""

from pathlib import Path
from typing import Annotated

import typer


def replay_alert(
    run: Annotated[Path, typer.Argument(exists=True, file_okay=False)],
    incident_id: Annotated[str, typer.Argument(help="Alert ID from triage.json.")],
    evidence_dir: Annotated[
        Path, typer.Argument(help="New directory for query evidence.")
    ],
) -> None:
    """Rerun an alert using its saved settings and compare it with the original."""
    try:
        from siops.triage_replay import replay_triage_alert

        result = replay_triage_alert(run, incident_id, evidence_dir)
    except ModuleNotFoundError as error:
        if error.name != "duckdb":
            raise
        raise typer.BadParameter(
            "replay requires the SIOps[telemetry] extra"
        ) from error
    except (OSError, ValueError) as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(result.model_dump_json(indent=2))
    if result.status == "different":
        raise typer.Exit(code=1)
