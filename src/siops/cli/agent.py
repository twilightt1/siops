"""Run a bounded offline investigation with replayable evidence."""

from enum import StrEnum
from math import isfinite
from pathlib import Path
from typing import Annotated

import typer

from siops.agent.evidence import EvidenceStore
from siops.agent.investigation import Investigator, Policy
from siops.agent.priorities import resolve_priorities
from siops.agent.tools import InvestigationTools
from siops.telemetry import Availability, Signal
from siops.telemetry.missing import MaskMode

from ._log_options import AllLogsOption, LogContainsOption, resolve_log_contains
from ._priorities import PriorityOption, parse_service_priorities
from ._windows import incident_windows


class ReasonerChoice(StrEnum):
    DETERMINISTIC = "deterministic"
    LLM_ONLY = "llm-only"
    HYBRID = "hybrid"


def investigate_agent(
    bundle: Annotated[Path, typer.Argument(help="Incident Bundle directory.")],
    evidence_dir: Annotated[
        Path, typer.Option(help="Directory to write evidence artifacts.")
    ],
    policy: Annotated[Policy, typer.Option()] = Policy.FIXED,
    queries: Annotated[int, typer.Option(min=0)] = 5,
    timeout: Annotated[float, typer.Option(min=0.01)] = 30,
    window_seconds: Annotated[int, typer.Option(min=1)] = 60,
    incident_at: Annotated[
        str | None,
        typer.Option(
            help="ISO 8601 timestamp with offset. Defaults to the bundle midpoint."
        ),
    ] = None,
    mask_seed: Annotated[
        int | None, typer.Option(help="Optional seed for missing-telemetry replay.")
    ] = None,
    mask_percent: Annotated[
        int | None,
        typer.Option(
            min=0, max=100, help="Target percentage with --mask-seed. Defaults to 30."
        ),
    ] = None,
    mask_mode: Annotated[
        MaskMode | None, typer.Option(help="Mask cells or cluster losses by service.")
    ] = None,
    delay_values: Annotated[
        list[str] | None,
        typer.Option(
            "--delay",
            help="Simulate SIGNAL=SECONDS before the replay cutoff. Repeat for more signals.",
        ),
    ] = None,
    reasoner: Annotated[ReasonerChoice, typer.Option()] = ReasonerChoice.DETERMINISTIC,
    model: Annotated[
        str | None, typer.Option(help="Installed local Ollama model.")
    ] = None,
    model_tokens: Annotated[int, typer.Option(min=512)] = 4096,
    preserve_metric_attributes: Annotated[
        bool, typer.Option(help="Score each set of metric attributes separately.")
    ] = False,
    reference_end: Annotated[
        str | None,
        typer.Option(
            help="ISO 8601 timestamp with offset ending the reference window."
        ),
    ] = None,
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
) -> None:
    """Choose and audit telemetry queries, with optional local model reasoning."""
    if mask_seed is None and (mask_percent is not None or mask_mode is not None):
        raise typer.BadParameter("--mask-percent and --mask-mode require --mask-seed")
    selected_log_contains = resolve_log_contains(log_contains, all_logs)
    if not isfinite(min_score_margin):
        raise typer.BadParameter(
            "score margin must be finite", param_hint="--min-score-margin"
        )
    if min_score_margin and reasoner is not ReasonerChoice.DETERMINISTIC:
        raise typer.BadParameter(
            "score margin requires the deterministic reasoner",
            param_hint="--min-score-margin",
        )
    try:
        from siops.telemetry.replay import ReplayReader
    except ModuleNotFoundError as error:
        if error.name != "duckdb":
            raise
        typer.echo(
            "Install SIOps with the telemetry extra to run an investigation.", err=True
        )
        raise typer.Exit(code=1) from None

    try:
        reader = ReplayReader.from_bundle(bundle)
    except (OSError, ValueError):
        typer.echo(
            "Expected an Incident Bundle with a valid public manifest.", err=True
        )
        raise typer.Exit(code=1) from None
    reference, incident = incident_windows(
        reader.incident, incident_at, window_seconds, reference_end=reference_end
    )
    if delay_values:
        delays = {}
        for option in delay_values:
            try:
                name, text = option.split("=", 1)
                signal = Signal(name)
                seconds = int(text)
                if signal in delays or seconds < 0:
                    raise ValueError
            except ValueError as error:
                raise typer.BadParameter(
                    "expected one nonnegative integer delay per signal (e.g. metrics=15)",
                    param_hint="--delay",
                ) from error
            delays[signal] = seconds
        reader = ReplayReader(
            bundle, reader.incident, as_of=incident.end
        ).with_delayed_telemetry(delays)
    inventory = reader.get_services()
    if inventory.status is Availability.UNAVAILABLE:
        typer.echo("Bundle service inventory is unavailable.", err=True)
        raise typer.Exit(code=1)
    selections = parse_service_priorities(prioritize_service)
    try:
        priorities = resolve_priorities(selections, inventory.records)
    except ValueError as error:
        raise typer.BadParameter(
            str(error), param_hint="--prioritize-service"
        ) from error
    if mask_seed is not None:
        reader = reader.with_missing_telemetry(
            seed=mask_seed,
            percent=30 if mask_percent is None else mask_percent,
            mode=mask_mode or MaskMode.CELLS,
        )

    store = EvidenceStore(evidence_dir)
    tools = InvestigationTools(
        reader,
        reader.incident,
        inventory.records,
        store,
        max_queries=queries,
        timeout_seconds=timeout,
        as_of=incident.end,
    )
    if reasoner is ReasonerChoice.DETERMINISTIC:
        report = Investigator(
            policy,
            preserve_metric_attributes=preserve_metric_attributes,
            explore_services=explore_services,
            min_score_margin=min_score_margin,
            log_contains=selected_log_contains,
        ).run(
            tools,
            inventory.records,
            reference=reference,
            incident=incident,
            priorities=priorities,
        )
        typer.echo(report.model_dump_json(indent=2))
        return
    if not model:
        raise typer.BadParameter("--model is required for a local model reasoner")
    try:
        from siops.agent.reasoning import OllamaReasoner, ReasoningMode
        from siops.agent.workflow import InvestigationWorkflow
    except ModuleNotFoundError as error:
        if error.name not in {"langgraph", "langsmith"}:
            raise
        typer.echo(
            "Install SIOps with the agent extra for the LangGraph workflow.", err=True
        )
        raise typer.Exit(code=1) from None
    try:
        local = OllamaReasoner(model)
    except ValueError as error:
        raise typer.BadParameter(str(error)) from None
    result = InvestigationWorkflow(
        local,
        mode=ReasoningMode(reasoner.value),
        policy=policy,
        preserve_metric_attributes=preserve_metric_attributes,
        explore_services=explore_services,
        log_contains=selected_log_contains,
        max_tokens=model_tokens,
    ).run(
        tools,
        store,
        inventory.records,
        reference=reference,
        incident=incident,
        priorities=priorities,
    )
    typer.echo(result.model_dump_json(indent=2))
