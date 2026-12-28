from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from siops.agent.evidence import EvidenceStore
from siops.agent.investigation import Policy
from siops.agent.reasoning import ModelReply, ReasoningMode
from siops.agent.tools import InvestigationTools
from siops.agent.workflow import InvestigationWorkflow
from siops.telemetry import Incident, MetricPoint, ServiceId, Signal, TimeWindow
from siops.telemetry.bundle import write_incident_bundle
from siops.telemetry.replay import ReplayReader

FIRST = ServiceId(name="catalog")
SECOND = ServiceId(name="orders")
START = datetime(2027, 1, 4, 10, tzinfo=UTC)
MIDDLE = START + timedelta(seconds=10)
END = MIDDLE + timedelta(seconds=10)
REFERENCE = TimeWindow(start=START, end=MIDDLE)
INCIDENT = TimeWindow(start=MIDDLE, end=END)


class StubModel:
    def __init__(self, response: str, prompt_tokens: int = 50) -> None:
        self.reply = ModelReply(response, prompt_tokens, 10)
        self.prompts: list[str] = []
        self.system_prompts: list[str] = []

    def complete(
        self,
        system: str,
        user: str,
        *,
        context_tokens: int,
        output_tokens: int,
        timeout: float,
    ) -> ModelReply:
        assert context_tokens >= output_tokens and timeout > 0
        self.prompts.append(user)
        self.system_prompts.append(system)
        return self.reply


def _make_tools(tmp_path: Path) -> tuple[InvestigationTools, EvidenceStore]:
    bundle = write_incident_bundle(
        tmp_path / "ob-model",
        services=(FIRST, SECOND),
        incident=Incident(
            incident_id="ob-model",
            source="fixture",
            observation_start=START,
            observation_end=END,
            available_signals=(Signal.METRICS,),
        ),
        metrics=[
            MetricPoint(
                service=service,
                source="fixture",
                name="cpu",
                timestamp=window.start + timedelta(seconds=i),
                value=5 if service == FIRST and window == INCIDENT else 1,
            )
            for service in (FIRST, SECOND)
            for window in (REFERENCE, INCIDENT)
            for i in range(8)
        ],
    )
    reader = ReplayReader.from_bundle(bundle)
    store = EvidenceStore(tmp_path / "artifacts")
    return InvestigationTools(
        reader,
        reader.incident,
        [FIRST, SECOND],
        store,
        max_queries=2,
        timeout_seconds=30,
    ), store


def test_workflow_accepts_only_observed_evidence_and_accounts_for_tokens(
    tmp_path: Path,
) -> None:
    tools, store = _make_tools(tmp_path)
    model = StubModel('{"candidate":"s1","evidence":["e1"]}')
    run = InvestigationWorkflow(model, mode=ReasoningMode.HYBRID)
    result = run.run(
        tools, store, [FIRST, SECOND], reference=REFERENCE, incident=INCIDENT
    )
    assert (
        result.conclusion.outcome == "supported"
        and result.conclusion.candidate == FIRST
    )
    assert result.conclusion.evidence == (result.investigation.calls[0].evidence,)
    assert result.investigation.model_tokens == 60
    assert "detector_candidates" in model.prompts[0]
    baseline = InvestigationWorkflow(model, mode=ReasoningMode.LLM_ONLY)
    same = baseline.reason_from_report(
        result.investigation, store, reference=REFERENCE, incident=INCIDENT, timeout=20
    )
    assert same.candidate == FIRST
    assert "detector_candidates" not in model.prompts[1]
    assert len(tools.calls) == 2


def test_workflow_collects_evidence_in_the_supplied_service_order(
    tmp_path: Path,
) -> None:
    tools, store = _make_tools(tmp_path)
    model = StubModel('{"candidate":"s1","evidence":["e2"]}')
    result = InvestigationWorkflow(
        model,
        mode=ReasoningMode.HYBRID,
        policy=Policy.FIXED,
        log_contains=None,
    ).run(
        tools,
        store,
        [FIRST, SECOND],
        reference=REFERENCE,
        incident=INCIDENT,
        priorities={SECOND: 1},
    )
    assert [call.service for call in result.investigation.calls] == [SECOND, FIRST]
    assert result.investigation.log_contains is None
    assert "configured query" in model.system_prompts[0]
    assert result.investigation.candidates[0].service == FIRST


@pytest.mark.parametrize(
    ("response", "tokens", "outcome"),
    [
        ('{"candidate":"s1","evidence":["e2"]}', 50, "unsupported_citation"),
        ('{"candidate":"s1","evidence":["made-up"]}', 50, "unsupported_citation"),
        ('{"candidate":"s1","evidence":["e1"]}', 9999, "model_budget_exhausted"),
    ],
)
def test_workflow_refuses_unverified_or_overbudget_claims(
    tmp_path: Path, response: str, tokens: int, outcome: str
) -> None:
    tools, store = _make_tools(tmp_path)
    result = InvestigationWorkflow(
        StubModel(response, tokens), mode=ReasoningMode.LLM_ONLY
    ).run(tools, store, [FIRST, SECOND], reference=REFERENCE, incident=INCIDENT)
    assert result.conclusion.outcome == outcome
    assert result.conclusion.candidate is None and not result.conclusion.evidence
