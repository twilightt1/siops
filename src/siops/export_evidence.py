"""Rewrite verified query records and citations for a content-stripped export."""

from dataclasses import replace
from pathlib import Path

from pydantic import BaseModel

from siops.agent.evidence import EvidenceRef, EvidenceStore
from siops.agent.investigation import InvestigationReport
from siops.agent.tools import ToolCall
from siops.telemetry import (
    LogQuery,
    LogRecord,
    MetricPoint,
    MetricQuery,
    QueryResult,
    Signal,
    TraceQuery,
    TraceSpan,
)
from siops.telemetry.content import stripped_attributes, stripped_fields
from siops.verification import check_call_artifact

_QUERY_MODELS: dict[Signal, type[BaseModel]] = {
    Signal.METRICS: MetricQuery,
    Signal.LOGS: LogQuery,
    Signal.TRACES: TraceQuery,
}
_RESULT_MODELS: dict[Signal, type[BaseModel]] = {
    Signal.METRICS: QueryResult[MetricPoint],
    Signal.LOGS: QueryResult[LogRecord],
    Signal.TRACES: QueryResult[TraceSpan],
}


def _strip_call(
    call: ToolCall, incident_id: str, source: EvidenceStore, target: EvidenceStore
) -> EvidenceRef:
    ref = call.evidence
    if ref is None:
        raise ValueError(f"missing evidence for {incident_id}")
    if issue := check_call_artifact(source, incident_id, call):
        raise ValueError(f"evidence verification failed for {incident_id}: {issue}")
    saved = source.load(ref)
    signal = call.signal
    query, response = saved["query"], saved["response"]
    if not isinstance(query, dict) or not isinstance(response, dict):
        raise ValueError(f"invalid evidence for {incident_id}")
    if signal is Signal.LOGS:
        query["contains"] = None
    response = _RESULT_MODELS[signal].model_validate(response).model_dump(mode="json")
    records = response["records"]
    fields = stripped_fields(signal)
    for point in records:
        point.update(fields)
        point["attributes"] = stripped_attributes(signal, point.get("attributes", {}))
    return target.save(
        incident_id=incident_id,
        signal=signal,
        request=_QUERY_MODELS[signal].model_validate(query),
        result=_RESULT_MODELS[signal].model_validate(response),
    )


def strip_evidence_content(
    report: InvestigationReport, incident_id: str, source_dir: Path, target_dir: Path
) -> InvestigationReport:
    source = EvidenceStore(source_dir, create=False)
    target = EvidenceStore(target_dir)
    refs = {}
    calls = []
    for call in report.calls:
        new = _strip_call(call, incident_id, source, target)
        refs[call.evidence] = new
        calls.append(replace(call, evidence=new))
    candidates = []
    for candidate in report.candidates:
        if not candidate.evidence or any(ref not in refs for ref in candidate.evidence):
            raise ValueError(f"unsupported candidate evidence for {incident_id}")
        candidates.append(
            candidate.model_copy(
                update={"evidence": tuple(refs[ref] for ref in candidate.evidence)}
            )
        )
    return report.model_copy(
        update={
            "calls": tuple(calls),
            "candidates": tuple(candidates),
            "log_contains": None,
        }
    )
