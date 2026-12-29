"""Verify a benchmark run without reading bundles or evaluator labels."""

from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from siops.agent.evidence import EvidenceStore
from siops.agent.investigation import InvestigationReport
from siops.benchmark import Prediction, PredictionLedger
from siops.telemetry.models import TelemetryModel
from siops.verification import (
    EvidenceIssue,
    evidence_store,
    verify_investigation_evidence,
)


class BenchmarkEvidenceIssue(EvidenceIssue):
    condition: str
    seed: int
    arm: str


class BenchmarkEvidenceReport(TelemetryModel):
    status: Literal["verified", "failed"]
    agent_predictions: int
    snapshot_predictions: int
    queries: int
    verified_queries: int
    issues: tuple[BenchmarkEvidenceIssue, ...]


def _store_for_prediction(run: Path, row: Prediction) -> EvidenceStore | None:
    directory = run
    for part in ("evidence", row.case_id, row.condition, str(row.seed), row.arm):
        directory = directory / part
        if directory.is_symlink():
            return None
    return evidence_store(directory)


def verify_benchmark_evidence(run: Path) -> BenchmarkEvidenceReport:
    """Check the saved agent evidence and count snapshot predictions separately."""
    path = run / "predictions.json"
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected a local predictions.json file")
    try:
        ledger = PredictionLedger.model_validate_json(path.read_bytes())
    except ValidationError:
        raise ValueError("invalid benchmark prediction ledger") from None

    agents = queries = verified = 0
    issues: list[BenchmarkEvidenceIssue] = []
    for row in ledger.predictions:
        if not isinstance(row.report, InvestigationReport):
            continue
        agents += 1
        queries += len(row.report.calls)
        store = _store_for_prediction(run, row)
        count, problems = verify_investigation_evidence(row.case_id, row.report, store)
        verified += count
        issues.extend(
            BenchmarkEvidenceIssue(
                incident_id=issue.incident_id,
                reason=issue.reason,
                query=issue.query,
                service=issue.service,
                artifact_id=issue.artifact_id,
                condition=row.condition,
                seed=row.seed,
                arm=row.arm,
            )
            for issue in problems
        )
    return BenchmarkEvidenceReport(
        status="failed" if issues else "verified",
        agent_predictions=agents,
        snapshot_predictions=len(ledger.predictions) - agents,
        queries=queries,
        verified_queries=verified,
        issues=tuple(issues),
    )
