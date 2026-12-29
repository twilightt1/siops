"""Shared command-line options for service log queries."""

from typing import Annotated

import typer

from siops.agent.investigation import DEFAULT_LOG_CONTAINS

LogContainsOption = Annotated[
    str | None, typer.Option(help="Case-sensitive substring for log evidence.")
]
AllLogsOption = Annotated[
    bool, typer.Option("--all-logs", help="Use volume changes across all service logs.")
]


def resolve_log_contains(
    substring: str | None, all_logs: bool, *, strip_content: bool = False
) -> str | None:
    if strip_content:
        if substring is not None:
            raise typer.BadParameter(
                "--strip-content uses all logs; omit --log-contains"
            )
        return None
    if substring == "":
        raise typer.BadParameter(
            "supply a nonempty substring", param_hint="--log-contains"
        )
    if all_logs:
        if substring is not None:
            raise typer.BadParameter("use either --all-logs or --log-contains")
        return None
    return DEFAULT_LOG_CONTAINS if substring is None else substring
