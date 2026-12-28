"""Keep telemetry collection and local model reasoning in separate graph nodes."""

from collections.abc import Iterable, Mapping
from time import monotonic
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from siops.telemetry import ServiceId, TimeWindow
from siops.telemetry.models import TelemetryModel

from .evidence import EvidenceStore
from .investigation import (
    DEFAULT_LOG_CONTAINS,
    InvestigationReport,
    Investigator,
    Policy,
)
from .reasoning import (
    ReasonedConclusion,
    ReasoningMode,
    ReasoningModel,
    conclude,
    prepare_evidence,
)
from .scheduling import QueryScheduler
from .tools import InvestigationTools


class WorkflowResult(TelemetryModel):
    investigation: InvestigationReport
    conclusion: ReasonedConclusion


class _State(TypedDict, total=False):
    investigation: InvestigationReport
    conclusion: ReasonedConclusion


class InvestigationWorkflow:
    """Run one audited selection policy and one grounded model decision."""

    def __init__(
        self,
        model: ReasoningModel,
        *,
        mode: ReasoningMode,
        policy: Policy = Policy.FIXED,
        preserve_metric_attributes: bool = False,
        explore_services: int | None = None,
        log_contains: str | None = DEFAULT_LOG_CONTAINS,
        max_tokens: int = 4096,
        output_tokens: int = 128,
    ) -> None:
        self.model = model
        self.mode = mode
        self.policy = policy
        self.preserve_metric_attributes = preserve_metric_attributes
        self.explore_services = explore_services
        self.log_contains = log_contains
        self.max_tokens = max_tokens
        self.output_tokens = output_tokens

    def run(
        self,
        tools: InvestigationTools,
        store: EvidenceStore,
        services: Iterable[ServiceId],
        *,
        reference: TimeWindow,
        incident: TimeWindow,
        priorities: Mapping[ServiceId, float] | None = None,
        scheduler: QueryScheduler | None = None,
    ) -> WorkflowResult:
        def observe(state: _State) -> _State:
            report = Investigator(
                self.policy,
                preserve_metric_attributes=self.preserve_metric_attributes,
                explore_services=self.explore_services,
                log_contains=self.log_contains,
                scheduler=scheduler,
            ).run(
                tools,
                services,
                reference=reference,
                incident=incident,
                priorities=priorities,
            )
            return {"investigation": report}

        def reason(state: _State) -> _State:
            report = state["investigation"]
            conclusion = self.reason_from_report(
                report,
                store,
                reference=reference,
                incident=incident,
                timeout=tools.remaining_seconds,
            )
            used = conclusion.prompt_tokens + conclusion.completion_tokens
            if conclusion.outcome == "supported" and tools.remaining_seconds <= 0:
                conclusion = ReasonedConclusion(
                    mode=self.mode,
                    outcome="deadline_exhausted",
                    prompt_tokens=conclusion.prompt_tokens,
                    completion_tokens=conclusion.completion_tokens,
                )
            return {
                "conclusion": conclusion,
                "investigation": report.model_copy(update={"model_tokens": used}),
            }

        graph = StateGraph(_State)
        graph.add_node("observe", observe)
        graph.add_node("reason", reason)
        graph.add_edge(START, "observe")
        graph.add_edge("observe", "reason")
        graph.add_edge("reason", END)
        with tracing_context(enabled=False):
            return WorkflowResult.model_validate(graph.compile().invoke({}))

    def reason_from_report(
        self,
        report: InvestigationReport,
        store: EvidenceStore,
        *,
        reference: TimeWindow,
        incident: TimeWindow,
        timeout: float,
    ) -> ReasonedConclusion:
        started = monotonic()
        prepared = prepare_evidence(
            report, store, reference=reference, incident=incident, mode=self.mode
        )
        return conclude(
            prepared,
            self.model,
            mode=self.mode,
            max_tokens=self.max_tokens,
            output_tokens=self.output_tokens,
            timeout=timeout - (monotonic() - started),
        )
