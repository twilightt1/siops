"""Display the public metadata of an Incident Bundle."""

import json
from collections import Counter
from pathlib import Path
from typing import Annotated

import typer

from siops.telemetry import Availability, Signal
from siops.telemetry.missing import MaskMode, sample_missing_cells


def inspect_bundle(
    bundle: Annotated[Path, typer.Argument(help="Incident Bundle directory.")],
    seed: Annotated[
        int | None, typer.Option(help="Seed for a missing-telemetry variant.")
    ] = None,
    mask_percent: Annotated[
        int | None,
        typer.Option(
            min=0, max=100, help="Target percentage with --seed. Defaults to 30."
        ),
    ] = None,
    mask_mode: Annotated[
        MaskMode | None, typer.Option(help="Mask cells or cluster losses by service.")
    ] = None,
) -> None:
    """Print the public observation window, services and telemetry summary as JSON."""
    if mask_percent is not None and seed is None:
        raise typer.BadParameter("--mask-percent requires --seed")
    if mask_mode is not None and seed is None:
        raise typer.BadParameter("--mask-mode requires --seed")

    try:
        import pyarrow.parquet as pq  # type: ignore[import-untyped]

        from siops.telemetry.replay import ReplayReader
    except ModuleNotFoundError as error:
        if error.name not in {"pyarrow", "duckdb"}:
            raise
        typer.echo(
            "Install SIOps with the telemetry extra to inspect a bundle.", err=True
        )
        raise typer.Exit(code=1) from None

    try:
        reader = ReplayReader.from_bundle(bundle)
    except (OSError, ValueError):
        typer.echo(
            "Expected an Incident Bundle with a valid public manifest.", err=True
        )
        raise typer.Exit(code=1) from None

    inventory = reader.get_services()
    mask = None
    if seed is not None:
        if inventory.status is Availability.UNAVAILABLE:
            typer.echo("Service inventory is unavailable for masking.", err=True)
            raise typer.Exit(code=1)
        percent = 30 if mask_percent is None else mask_percent
        mode = mask_mode or MaskMode.CELLS
        cells = sample_missing_cells(
            inventory.records,
            incident_id=reader.incident.incident_id,
            seed=seed,
            percent=percent,
            mode=mode,
        )
        by_signal = Counter(signal for _, signal in cells)
        by_service = Counter(service for service, _ in cells)
        mask = {
            "seed": seed,
            "target_percent": percent,
            "mode": mode.value,
            "fully_masked_services": sum(
                count == len(Signal) for count in by_service.values()
            ),
            "total_cells": len(set(inventory.records)) * len(Signal),
            "masked_cells": len(cells),
            "masked_by_modality": {
                signal.value: by_signal[signal] for signal in Signal
            },
        }

    telemetry = {}
    for signal in Signal:
        path = bundle / f"{signal.value}.parquet"
        rows = None
        if (
            signal in reader.incident.available_signals
            and not path.is_symlink()
            and path.is_file()
        ):
            try:
                rows = pq.read_metadata(path).num_rows
            except (OSError, ValueError):
                pass
        status = (
            Availability.UNAVAILABLE
            if rows is None
            else (Availability.EMPTY if rows == 0 else Availability.OK)
        )
        telemetry[signal.value] = {"status": status, "stored_rows": rows}

    typer.echo(
        json.dumps(
            {
                "incident": reader.incident.model_dump(mode="json"),
                "service_inventory_status": inventory.status,
                "services": [
                    service.model_dump(mode="json") for service in inventory.records
                ],
                "telemetry": telemetry,
                "mask": mask,
            },
            indent=2,
        )
    )
