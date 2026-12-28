"""Read-only checks of the evidence referenced by a saved triage run."""

from pathlib import Path
from typing import Literal

from siops.agent.evidence import EvidenceStore
from siops.agent.tools import ToolCall
from siops.telemetry import Availability, ServiceId, TimeWindow
from siops.telemetry.models import TelemetryModel
from siops.triage import TriageRun

ArtifactIssue = Literal["missing", "invalid", "ledger_mismatch"]


class EvidenceIssue(TelemetryModel):
    incident_id: str
    reason: ArtifactIssue | Literal["unsupported_candidate"]
    query: int | None = None
    service: ServiceId | None = None
    artifact_id: str | None = None


class VerificationReport(TelemetryModel):
    status: Literal["verified", "failed"]
    alerts: int
    queries: int
    verified_queries: int
    issues: tuple[EvidenceIssue, ...]


def read_triage_run(run_dir: Path) -> TriageRun:
    summary = run_dir / "triage.json"
    if summary.is_symlink():
        raise ValueError("triage summary must be a local file")
    run = TriageRun.model_validate_json(summary.read_bytes())
    for index, entry in enumerate(run.entries, 1):
        if entry.incident_id != f"alert-{index:04d}":
            raise ValueError("invalid triage incident ID")
        if (run_dir / entry.incident_id).is_symlink():
            raise ValueError("triage incident must be a local directory")
    return run


def evidence_store(directory: Path) -> EvidenceStore | None:
    if directory.is_symlink() or not directory.is_dir():
        return None
    return EvidenceStore(directory, create=False)


def check_call_artifact(
    store: EvidenceStore | None, incident_id: str, call: ToolCall
) -> ArtifactIssue | None:
    """Check artifact integrity and the query metadata shared with the report."""
    if call.evidence is None or store is None:
        return "missing"
    try:
        artifact = store.load(call.evidence)
        if not isinstance(artifact, dict):
            return "invalid"
        query, response = artifact.get("query"), artifact.get("response")
        if (
            artifact.get("schema_version") != "0.1"
            or not isinstance(query, dict)
            or not isinstance(response, dict)
        ):
            return "invalid"
        service = ServiceId.model_validate(query.get("service"))
        window = TimeWindow.model_validate(query.get("window"))
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError):
        return "invalid"
    if (
        artifact.get("incident_id") != incident_id
        or artifact.get("signal") != call.signal.value
        or service != call.service
        or window != call.window
        or response.get("status") != call.status
        or call.status == "error"
    ):
        return "ledger_mismatch"
    return None


def verify_triage_evidence(run_dir: Path) -> VerificationReport:
    run = read_triage_run(run_dir)
    issues = []
    queries = verified = 0
    for entry in run.entries:
        report = entry.investigation
        if report is None:
            continue
        store = evidence_store(run_dir / entry.incident_id / "evidence")
        supported = set()
        for call in report.calls:
            queries += 1
            issue = check_call_artifact(store, entry.incident_id, call)
            if issue is None:
                verified += 1
                if call.evidence and call.status == Availability.OK and not call.late:
                    supported.add((call.service, call.evidence))
            else:
                issues.append(
                    EvidenceIssue(
                        incident_id=entry.incident_id,
                        reason=issue,
                        query=call.number,
                        artifact_id=call.evidence.artifact_id
                        if call.evidence
                        else None,
                    )
                )
        for candidate in report.candidates:
            for ref in candidate.evidence or (None,):
                if (candidate.service, ref) not in supported:
                    issues.append(
                        EvidenceIssue(
                            incident_id=entry.incident_id,
                            reason="unsupported_candidate",
                            service=candidate.service,
                            artifact_id=ref.artifact_id if ref else None,
                        )
                    )
    return VerificationReport(
        status="failed" if issues else "verified",
        alerts=len(run.entries),
        queries=queries,
        verified_queries=verified,
        issues=tuple(issues),
    )
