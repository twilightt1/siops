"""Freeze a bounded Collector observation into a replayable incident bundle."""

from pathlib import Path
from typing import Annotated

import typer

from siops.adapters.otlp import OTLPFileReader
from siops.telemetry import TimeWindow

from ._content_options import StripContentOption


def capture_otlp(
    directory: Annotated[
        Path, typer.Argument(exists=True, file_okay=False, readable=True)
    ],
    bundle: Annotated[Path, typer.Argument(help="New destination bundle directory.")],
    incident_id: Annotated[
        str, typer.Option(help="Public incident identifier, for example live-001.")
    ],
    start: Annotated[
        str, typer.Option(help="Inclusive ISO 8601 timestamp with offset.")
    ],
    end: Annotated[str, typer.Option(help="Exclusive ISO 8601 timestamp with offset.")],
    strip_content: StripContentOption = False,
) -> None:
    """Capture an OpenTelemetry Collector JSON Lines window as Parquet."""
    try:
        window = TimeWindow.model_validate({"start": start, "end": end})
        reader = OTLPFileReader(
            directory,
            incident_id=incident_id,
            window=window,
            strip_content=strip_content,
        )
        if not reader.get_services().records:
            raise ValueError("no service telemetry was found in the capture window")
        reader.export_bundle(bundle)
    except ModuleNotFoundError as error:
        if error.name != "pyarrow":
            raise
        raise typer.BadParameter(
            "capture requires the SIOps[telemetry] extra"
        ) from error
    except (OSError, ValueError) as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(reader.incident.model_dump_json())
