"""Detect incidents from probe logs and launch audited local investigations."""

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Annotated

import typer

from siops.agent.investigation import Investigator, Policy
from siops.alerts import ProbeOutcome
from siops.triage import TriageSession, triage_probes
from siops.watch import WatchEvent, watch_probes

from ._content_options import StripContentOption
from ._log_options import AllLogsOption, LogContainsOption, resolve_log_contains
from ._priorities import PriorityOption, parse_service_priorities


def _read_probes(path: Path) -> Iterator[ProbeOutcome]:
    with path.open("r", encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if line.strip():
                try:
                    yield ProbeOutcome.model_validate_json(line)
                except ValueError as error:
                    raise ValueError(f"invalid probe at line {number}") from error


def triage_capture(
    probes: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
    telemetry: Annotated[Path, typer.Argument(exists=True, file_okay=False)],
    output: Annotated[Path, typer.Argument(help="New directory for triage output.")],
    failures: Annotated[int, typer.Option(min=1)] = 2,
    recoveries: Annotated[int, typer.Option(min=1)] = 2,
    max_gap_seconds: Annotated[int, typer.Option(min=1)] = 10,
    window_seconds: Annotated[int, typer.Option(min=1)] = 30,
    queries: Annotated[int, typer.Option(min=1)] = 5,
    timeout: Annotated[float, typer.Option(min=0.01)] = 30,
    policy: Annotated[Policy, typer.Option()] = Policy.FIXED,
    preserve_metric_attributes: Annotated[
        bool, typer.Option(help="Score each set of metric attributes separately.")
    ] = False,
    bundle_input: Annotated[
        bool, typer.Option(help="Read telemetry from a recorded Parquet bundle.")
    ] = False,
    prioritize_service: PriorityOption = None,
    explore_services: Annotated[
        int | None,
        typer.Option(min=0, help="Query distinct services before policy follow-ups."),
    ] = None,
    min_score_margin: Annotated[
        float, typer.Option(min=0, help="Abstain below this deterministic score gap.")
    ] = 0.0,
    log_contains: LogContainsOption = None,
    all_logs: AllLogsOption = False,
    strip_content: StripContentOption = False,
) -> None:
    """Detect probe failure episodes and capture and investigate their telemetry."""
    selected_log_contains = resolve_log_contains(
        log_contains, all_logs or strip_content
    )
    try:
        result = triage_probes(
            _read_probes(probes),
            telemetry,
            output,
            failures=failures,
            recoveries=recoveries,
            max_gap=timedelta(seconds=max_gap_seconds),
            window=timedelta(seconds=window_seconds),
            max_queries=queries,
            timeout=timeout,
            bundle_input=bundle_input,
            strip_content=strip_content,
            prioritize_services=parse_service_priorities(prioritize_service),
            investigator=Investigator(
                policy,
                preserve_metric_attributes=preserve_metric_attributes,
                explore_services=explore_services,
                min_score_margin=min_score_margin,
                log_contains=selected_log_contains,
            ),
        )
    except ModuleNotFoundError as error:
        if error.name not in {"duckdb", "pyarrow"}:
            raise
        raise typer.BadParameter(
            "triage requires the SIOps[telemetry] extra"
        ) from error
    except (OSError, ValueError) as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(result.model_dump_json(indent=2))


def watch_capture(
    probes: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
    telemetry: Annotated[Path, typer.Argument(exists=True, file_okay=False)],
    output: Annotated[
        Path, typer.Argument(help="New directory for live incident output.")
    ],
    failures: Annotated[int, typer.Option(min=1)] = 2,
    recoveries: Annotated[int, typer.Option(min=1)] = 2,
    max_gap_seconds: Annotated[int, typer.Option(min=1)] = 10,
    window_seconds: Annotated[int, typer.Option(min=1)] = 30,
    queries: Annotated[int, typer.Option(min=1)] = 5,
    timeout: Annotated[float, typer.Option(min=0.01)] = 30,
    settle_seconds: Annotated[float, typer.Option(min=0)] = 5,
    idle_timeout: Annotated[float | None, typer.Option(min=0.1)] = None,
    policy: Annotated[Policy, typer.Option()] = Policy.FIXED,
    preserve_metric_attributes: Annotated[
        bool, typer.Option(help="Score each set of metric attributes separately.")
    ] = False,
    prioritize_service: PriorityOption = None,
    explore_services: Annotated[
        int | None,
        typer.Option(min=0, help="Query distinct services before policy follow-ups."),
    ] = None,
    min_score_margin: Annotated[
        float, typer.Option(min=0, help="Abstain below this deterministic score gap.")
    ] = 0.0,
    log_contains: LogContainsOption = None,
    all_logs: AllLogsOption = False,
    strip_content: StripContentOption = False,
) -> None:
    """Follow appended probe outcomes and emit alert and investigation events."""
    selected_log_contains = resolve_log_contains(
        log_contains, all_logs or strip_content
    )
    try:

        def emit(event: WatchEvent) -> None:
            typer.echo(event.model_dump_json())

        watch_probes(
            probes,
            output,
            TriageSession(
                telemetry,
                failures=failures,
                recoveries=recoveries,
                max_gap=timedelta(seconds=max_gap_seconds),
                window=timedelta(seconds=window_seconds),
                max_queries=queries,
                timeout=timeout,
                strip_content=strip_content,
                prioritize_services=parse_service_priorities(prioritize_service),
                investigator=Investigator(
                    policy,
                    preserve_metric_attributes=preserve_metric_attributes,
                    explore_services=explore_services,
                    min_score_margin=min_score_margin,
                    log_contains=selected_log_contains,
                ),
            ),
            emit=emit,
            settle=timedelta(seconds=settle_seconds),
            idle_timeout=idle_timeout,
        )
    except KeyboardInterrupt:
        return
    except ModuleNotFoundError as error:
        if error.name != "pyarrow":
            raise
        raise typer.BadParameter("watch requires the SIOps[telemetry] extra") from error
    except (OSError, OverflowError, ValueError) as error:
        raise typer.BadParameter(str(error)) from error
