"""Write HTTP probe completions in the format consumed by watch and triage."""

from datetime import UTC, datetime
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from itertools import count, islice
from math import isfinite
from pathlib import Path
from time import monotonic, sleep
from typing import Annotated
from urllib.parse import urlsplit

import typer
from pydantic import ValidationError

from siops.alerts import ProbeOutcome
from siops.telemetry import ServiceId


def _status(connection: HTTPConnection, target: str) -> int | None:
    try:
        connection.request("GET", target)
        with connection.getresponse() as response:
            return response.status if 100 <= response.status <= 599 else None
    except (HTTPException, OSError):
        return None
    finally:
        connection.close()


def record_http_probes(
    url: Annotated[str, typer.Argument(help="HTTP or HTTPS endpoint to poll.")],
    output: Annotated[Path, typer.Argument(help="New JSON Lines output file.")],
    service: Annotated[str, typer.Option(help="Service name to use in the probe log.")],
    namespace: Annotated[str | None, typer.Option()] = None,
    environment: Annotated[str | None, typer.Option()] = None,
    interval: Annotated[float, typer.Option(min=0.01)] = 2,
    timeout: Annotated[float, typer.Option(min=0.01)] = 3,
    samples: Annotated[int | None, typer.Option(min=1)] = None,
) -> None:
    """Poll an HTTP endpoint and append completed outcomes as JSON Lines."""
    try:
        endpoint = urlsplit(url)
        host, port = endpoint.hostname, endpoint.port
        if (
            endpoint.scheme not in {"http", "https"}
            or not host
            or endpoint.username is not None
            or endpoint.password is not None
            or "#" in url
            or any(not 33 <= ord(char) <= 126 for char in url)
        ):
            raise ValueError("invalid URL")
    except ValueError as error:
        raise typer.BadParameter(
            "Use an absolute HTTP or HTTPS URL without credentials or fragments.",
            param_hint="URL",
        ) from error
    try:
        identity = ServiceId(name=service, namespace=namespace, environment=environment)
    except ValidationError as error:
        raise typer.BadParameter(
            "Use a non-empty service name, namespace and environment when supplied."
        ) from error
    if not isfinite(interval) or not isfinite(timeout):
        raise typer.BadParameter("Probe interval and timeout must be finite.")

    connection_type = HTTPSConnection if endpoint.scheme == "https" else HTTPConnection
    target = endpoint.path or "/"
    if endpoint.query:
        target += "?" + endpoint.query
    due = monotonic()
    try:
        with output.open("x", encoding="utf-8") as stream:
            for _ in islice(count(), samples):
                sleep(max(0.0, due - monotonic()))
                due = monotonic() + interval
                status = _status(connection_type(host, port, timeout=timeout), target)
                outcome = ProbeOutcome(
                    observed_at=datetime.now(UTC), service=identity, status=status
                )
                stream.write(outcome.model_dump_json() + "\n")
                stream.flush()
    except KeyboardInterrupt:
        return
    except OSError as error:
        raise typer.BadParameter(str(error), param_hint="OUTPUT") from error
