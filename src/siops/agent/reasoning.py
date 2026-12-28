"""Bounded local model decisions verified against stored evidence."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from http.client import HTTPConnection, HTTPException
from statistics import median
from time import monotonic
from typing import Annotated, Protocol, TypedDict, cast

from pydantic import Field, StringConstraints

from siops.rca.rankers import build_dependencies
from siops.telemetry import Availability, ServiceId, Signal, TimeWindow, TraceSpan
from siops.telemetry.models import NonEmptyText, TelemetryModel

from .evidence import EvidenceRef, EvidenceStore
from .investigation import DEFAULT_LOG_CONTAINS, InvestigationReport


class ReasoningMode(StrEnum):
    LLM_ONLY = "llm-only"
    HYBRID = "hybrid"


class ModelDecision(TelemetryModel):
    candidate: str | None
    evidence: tuple[str, ...] = Field(max_length=5)


class ReasonedConclusion(TelemetryModel):
    mode: ReasoningMode
    outcome: str
    candidate: ServiceId | None = None
    evidence: tuple[EvidenceRef, ...] = ()
    prompt_tokens: int = 0
    completion_tokens: int = 0


@dataclass(frozen=True)
class ModelReply:
    text: str
    prompt_tokens: int
    completion_tokens: int


class ReasoningModel(Protocol):
    def complete(
        self,
        system: str,
        user: str,
        *,
        context_tokens: int,
        output_tokens: int,
        timeout: float,
    ) -> ModelReply: ...


class ModelCallError(RuntimeError):
    """The model endpoint failed or did not account for token use."""


class ModelIdentityError(RuntimeError):
    """An installed model no longer matches a locked digest."""


class OllamaModelIdentity(TelemetryModel):
    name: NonEmptyText
    digest: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class _Usage(TypedDict):
    prompt_tokens: int
    completion_tokens: int


class OllamaReasoner:
    """Send compact evidence to an installed Ollama model on loopback."""

    def __init__(
        self, model: str, *, port: int = 11434, expected_digest: str | None = None
    ) -> None:
        if not model or model.endswith(":cloud") or not 1 <= port <= 65535:
            raise ValueError(
                "an installed local Ollama model and valid port are required"
            )
        self.model = model
        self.port = port
        self.expected_digest = expected_digest

    def _find_local_model(self, conn: HTTPConnection) -> dict[str, object]:
        conn.request("GET", "/api/tags")
        response = conn.getresponse()
        if response.status != 200:
            raise ModelCallError("local Ollama model inventory unavailable")
        models = json.loads(response.read())["models"]
        if not isinstance(models, list):
            raise ModelCallError("local Ollama model inventory is invalid")
        for item in models:
            if not isinstance(item, dict):
                continue
            name, size = item.get("name"), item.get("size")
            if (
                not isinstance(name, str)
                or name not in {self.model, f"{self.model}:latest"}
                or type(size) is not int
                or size <= 64 * 1024**2
                or item.get("remote_host")
            ):
                continue
            if (
                self.expected_digest is not None
                and item.get("digest") != self.expected_digest
            ):
                raise ModelIdentityError(
                    f"local Ollama model {self.model!r} changed digest"
                )
            return cast(dict[str, object], item)
        raise ModelCallError(f"Ollama model {self.model!r} is not installed locally")

    def identify(self, *, timeout: float) -> OllamaModelIdentity:
        """Read the local model's canonical name and digest before a run."""
        conn = HTTPConnection("127.0.0.1", port=self.port, timeout=timeout)
        try:
            item = self._find_local_model(conn)
            return OllamaModelIdentity.model_validate(
                {"name": item["name"], "digest": item["digest"]}
            )
        except (OSError, HTTPException, KeyError, TypeError, ValueError) as error:
            raise ModelCallError(
                "could not identify the installed Ollama model"
            ) from error
        finally:
            conn.close()

    def complete(
        self,
        system: str,
        user: str,
        *,
        context_tokens: int,
        output_tokens: int,
        timeout: float,
    ) -> ModelReply:
        deadline = monotonic() + timeout
        conn = HTTPConnection("127.0.0.1", port=self.port, timeout=timeout)
        try:
            self._find_local_model(conn)
            body = json.dumps(
                {
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    "stream": False,
                    "think": False,
                    "format": ModelDecision.model_json_schema(),
                    "options": {
                        "temperature": 0,
                        "seed": 4101,
                        "num_ctx": context_tokens,
                        "num_predict": output_tokens,
                    },
                }
            )
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise ModelCallError("local model deadline exhausted before inference")
            conn.timeout = remaining
            if conn.sock is not None:
                conn.sock.settimeout(remaining)
            conn.request(
                "POST",
                "/api/chat",
                body=body.encode(),
                headers={"Content-Type": "application/json"},
            )
            response = conn.getresponse()
            if response.status != 200:
                raise ModelCallError("local model request failed")
            payload = json.loads(response.read())
            prompt = payload["prompt_eval_count"]
            completion = payload["eval_count"]
            content = payload["message"]["content"]
            if (
                type(prompt) is not int
                or type(completion) is not int
                or not isinstance(content, str)
                or min(prompt, completion) < 0
            ):
                raise ModelCallError("local model returned invalid token accounting")
            return ModelReply(content, prompt, completion)
        except (OSError, HTTPException, KeyError, TypeError, ValueError) as error:
            raise ModelCallError("local model did not return a usable reply") from error
        finally:
            conn.close()


def _compact(
    records: list[dict[str, object]],
    signal: Signal,
    reference: TimeWindow,
    incident: TimeWindow,
) -> object:
    def scoped(window: TimeWindow) -> list[dict[str, object]]:
        key = "start" if signal is Signal.TRACES else "timestamp"
        return [
            row
            for row in records
            if window.contains(datetime.fromisoformat(cast(str, row[key])))
        ]

    def stats(rows: Sequence[dict[str, object]]) -> dict[str, object]:
        if signal is Signal.METRICS:
            values: dict[str, list[float]] = {}
            for row in rows:
                name = cast(str, row["name"])
                unit = row.get("unit")
                key = f"{name}[{unit}]" if unit else name
                values.setdefault(key, []).append(cast(float, row["value"]))
            return {
                name: [len(points), float(f"{median(points):.5g}")]
                for name, points in sorted(values.items())[:8]
            }
        return {"rows": len(rows)}

    return {"before": stats(scoped(reference)), "during": stats(scoped(incident))}


_DEFAULT_LOG_DESCRIPTION = "Log rows count matches for error."
_CONFIGURED_LOG_DESCRIPTION = (
    "Log rows count events matching the configured query. Unfiltered counts "
    "measure log volume and do not imply error severity."
)
_SYSTEM = (
    "Choose the most plausible root service using only the provided observations. "
    f"Each metric is [sample count, median]. {_DEFAULT_LOG_DESCRIPTION} "
    "A truncated batch can be incomplete. Causal certainty is not implied by a change. "
    "Return JSON with candidate (a service ID or null) and evidence (IDs for that service only). "
    "Return null with an empty evidence list when observations do not support a choice."
)


@dataclass(frozen=True)
class PreparedEvidence:
    prompt: str
    citations: dict[str, tuple[ServiceId, EvidenceRef]]
    services: dict[str, ServiceId]
    system: str = _SYSTEM


def prepare_evidence(
    report: InvestigationReport,
    store: EvidenceStore,
    *,
    reference: TimeWindow,
    incident: TimeWindow,
    mode: ReasoningMode,
) -> PreparedEvidence:
    citations: dict[str, tuple[ServiceId, EvidenceRef]] = {}
    services: dict[str, ServiceId] = {}
    names: dict[ServiceId, str] = {}
    observations = []
    observed_spans: list[TraceSpan] = []
    trace_evidence: dict[ServiceId, str] = {}
    for call in report.calls:
        if call.status is not Availability.OK or call.evidence is None or call.late:
            continue
        artifact = store.load(call.evidence)
        response = cast(dict[str, object], artifact["response"])
        if response.get("truncated"):
            continue
        records = cast(list[dict[str, object]], response["records"])
        alias = names.setdefault(call.service, f"s{len(names) + 1}")
        services[alias] = call.service
        evidence_id = f"e{call.number}"
        citations[evidence_id] = (call.service, call.evidence)
        if call.signal is Signal.TRACES:
            observed_spans.extend(TraceSpan.model_validate(row) for row in records)
            trace_evidence[call.service] = evidence_id
        observations.append(
            {
                "id": evidence_id,
                "service": alias,
                "modality": call.signal.value,
                "comparison": _compact(records, call.signal, reference, incident),
            }
        )

    payload: dict[str, object] = {
        "observations": observations,
        "services": {
            key: value.model_dump(mode="json", exclude_none=True)
            for key, value in services.items()
        },
    }
    edges = sorted(build_dependencies(observed_spans), key=lambda edge: -edge.calls)
    if edges:
        payload["observed_topology"] = [
            {
                "caller": names[edge.caller],
                "callee": names[edge.callee],
                "calls": edge.calls,
                "evidence": [trace_evidence[edge.caller], trace_evidence[edge.callee]],
            }
            for edge in edges[:6]
        ]
    if mode is ReasoningMode.HYBRID:
        payload["detector_candidates"] = [
            {
                "service": names[candidate.service],
                "score": round(candidate.score, 3),
                "evidence": [
                    key
                    for key, (_, ref) in citations.items()
                    if ref in candidate.evidence
                ],
            }
            for candidate in report.candidates
            if candidate.service in names
        ]
        supported = {
            ref for candidate in report.candidates for ref in candidate.evidence
        }
        citations = {
            key: value for key, value in citations.items() if value[1] in supported
        }
    return PreparedEvidence(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
        citations,
        services,
        _SYSTEM
        if report.log_contains == DEFAULT_LOG_CONTAINS
        else _SYSTEM.replace(_DEFAULT_LOG_DESCRIPTION, _CONFIGURED_LOG_DESCRIPTION),
    )


def conclude(
    prepared: PreparedEvidence,
    model: ReasoningModel,
    *,
    mode: ReasoningMode,
    max_tokens: int,
    output_tokens: int,
    timeout: float,
) -> ReasonedConclusion:
    if not prepared.citations:
        return ReasonedConclusion(mode=mode, outcome="insufficient_evidence")
    prompt_upper_bound = (
        len(prepared.system.encode()) + len(prepared.prompt.encode()) + 512
    )
    if (
        timeout <= 0
        or output_tokens <= 0
        or prompt_upper_bound + output_tokens > max_tokens
    ):
        return ReasonedConclusion(mode=mode, outcome="model_budget_exhausted")
    try:
        reply = model.complete(
            prepared.system,
            prepared.prompt,
            context_tokens=max_tokens,
            output_tokens=output_tokens,
            timeout=timeout,
        )
    except ModelCallError:
        return ReasonedConclusion(mode=mode, outcome="model_unavailable")
    usage: _Usage = {
        "prompt_tokens": reply.prompt_tokens,
        "completion_tokens": reply.completion_tokens,
    }
    if (
        reply.prompt_tokens + reply.completion_tokens > max_tokens
        or reply.completion_tokens > output_tokens
    ):
        return ReasonedConclusion(mode=mode, outcome="model_budget_exhausted", **usage)
    try:
        decision = ModelDecision.model_validate_json(reply.text)
    except ValueError:
        return ReasonedConclusion(mode=mode, outcome="invalid_model_response", **usage)
    if decision.candidate is None and not decision.evidence:
        return ReasonedConclusion(mode=mode, outcome="abstained", **usage)
    service = prepared.services.get(decision.candidate or "")
    references = [prepared.citations.get(key) for key in decision.evidence]
    if (
        service is None
        or not references
        or any(ref is None or ref[0] != service for ref in references)
    ):
        return ReasonedConclusion(mode=mode, outcome="unsupported_citation", **usage)
    evidence = tuple(dict.fromkeys(ref[1] for ref in references if ref is not None))
    return ReasonedConclusion(
        mode=mode, outcome="supported", candidate=service, evidence=evidence, **usage
    )
