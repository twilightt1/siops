"""Common CLI switches for telemetry content projection."""

from typing import Annotated

import typer

StripContentOption = Annotated[
    bool,
    typer.Option(
        help="Remove log bodies, span names and most attributes before saving."
    ),
]
