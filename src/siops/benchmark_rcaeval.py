"""Bridge one benchmark cohort to RCAEval's service-level scorer."""

import json
import re
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import ConfigDict, StrictBool, ValidationError

from siops.benchmark import Count, Prediction, PredictionLedger
from siops.benchmark_prepare import RCAEvalCaseMap, RCAEvalDataset
from siops.telemetry import ServiceId
from siops.telemetry.models import NonEmptyText, TelemetryModel

_SERVICE = re.compile(r"[a-z0-9][a-z0-9-]*")


class ExportRanking(StrEnum):
    OPERATIONAL = "operational"
    RAW = "raw"


class _OfficialAnswer(TelemetryModel):
    model_config = ConfigDict(extra="allow")
    case_id: NonEmptyText
    dataset: RCAEvalDataset
    source: NonEmptyText
    service: NonEmptyText
    fault: NonEmptyText
    indicator: NonEmptyText | None
    answer_in_candidates: StrictBool
    indicator_in_candidates: StrictBool
    n_candidate_services: Count
    n_candidate_indicators: Count


def _load_answers(
    path: Path, dataset: RCAEvalDataset
) -> dict[str, tuple[_OfficialAnswer, str]]:
    by_source: dict[str, tuple[_OfficialAnswer, str]] = {}
    ids: set[str] = set()
    with path.open(encoding="utf-8") as stream:
        for number, row in enumerate(stream, start=1):
            if not row.strip():
                continue
            try:
                answer = _OfficialAnswer.model_validate_json(row)
            except ValidationError as error:
                raise ValueError(f"invalid RCAEval answer at line {number}") from error
            if answer.dataset != dataset:
                raise ValueError(f"RCAEval answers must belong to {dataset.value}")
            if answer.case_id in ids or answer.source in by_source:
                raise ValueError(f"duplicate RCAEval answer at line {number}")
            ids.add(answer.case_id)
            by_source[answer.source] = answer, row.rstrip("\r\n")
    if not by_source:
        raise ValueError("RCAEval answers file contains no cases")
    return by_source


def _select(
    ledger: PredictionLedger, arm: str, condition: str, seed: int | None
) -> tuple[int, tuple[Prediction, ...]]:
    if arm not in {entry.name for entry in ledger.manifest.arms}:
        raise ValueError(f"unknown benchmark arm {arm!r}")
    conditions = {entry.name: entry for entry in ledger.manifest.conditions}
    selected = conditions.get(condition)
    if selected is None:
        raise ValueError(f"unknown benchmark condition {condition!r}")
    if seed is None:
        if len(selected.seeds) != 1:
            raise ValueError("select one seed when the condition has multiple seeds")
        seed = selected.seeds[0]
    if seed not in selected.seeds:
        raise ValueError(f"seed {seed} is not in condition {condition!r}")
    return seed, tuple(
        row
        for row in ledger.predictions
        if row.arm == arm and row.condition == condition and row.seed == seed
    )


def _case_parts(dataset: RCAEvalDataset, source: str) -> tuple[str, str, str]:
    prefix, separator, case = source.partition("_")
    parts = case.split("_")
    if not separator or prefix != dataset.value.replace("-", "") or len(parts) != 3:
        raise ValueError(
            f"case map contains an invalid source name for {dataset.value}"
        )
    service, fault, repetition = parts
    if (
        not _SERVICE.fullmatch(service)
        or not fault.isalnum()
        or not repetition.isdecimal()
    ):
        raise ValueError(
            "case map source does not identify a service, fault and repetition"
        )
    return service, fault, repetition


def _service_name(service: ServiceId) -> str:
    if (
        service.namespace is not None
        or service.environment is not None
        or not _SERVICE.fullmatch(service.name)
    ):
        raise ValueError("RCAEval export requires unqualified lowercase service names")
    return service.name


def _prediction(
    row: Prediction, answer_id: str, ranking: ExportRanking
) -> dict[str, object]:
    names = (
        []
        if ranking is ExportRanking.OPERATIONAL and row.abstained
        else [_service_name(service) for service in row.ranking]
    )
    usage: dict[str, int | float] = {
        "tool_calls": row.cost.queries,
        "wall_time_s": row.elapsed_seconds,
    }
    if row.conclusion is not None:
        usage["input_tokens"] = row.conclusion.prompt_tokens
        usage["output_tokens"] = row.conclusion.completion_tokens
    return {"case_id": answer_id, "ranks": names, "usage": usage}


def export_rcaeval_predictions(
    ledger: PredictionLedger,
    case_map: RCAEvalCaseMap,
    official_answers: Path,
    output: Path,
    *,
    arm: str,
    condition: str,
    seed: int | None = None,
    ranking: ExportRanking = ExportRanking.OPERATIONAL,
) -> Path:
    """Write matching predictions and unmodified official answers for one cohort."""
    output = output.parent.resolve(strict=True) / output.name
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    selected_seed, rows = _select(ledger, arm, condition, seed)
    answers = _load_answers(official_answers, case_map.dataset)
    raw_sources = {case.id: case.source for case in case_map.cases}
    if any(row.case_id not in raw_sources for row in rows):
        raise ValueError("RCAEval case map does not cover all selected predictions")

    exported_answers = []
    predictions = []
    for row in rows:
        service, fault, repetition = _case_parts(
            case_map.dataset, raw_sources[row.case_id]
        )
        source = f"{service}_{fault}/{repetition}"
        matched = answers.get(source)
        if matched is None:
            raise ValueError(
                f"no official RCAEval answer for benchmark case {row.case_id}"
            )
        answer, original = matched
        if (answer.service, answer.fault) != (service, fault):
            raise ValueError(
                f"official RCAEval label disagrees with case map for {row.case_id}"
            )
        predictions.append(_prediction(row, answer.case_id, ranking))
        exported_answers.append(original)

    manifest = {
        "dataset": case_map.dataset.value,
        "ranking": ranking.value,
        "scope": "service",
        "arm": arm,
        "condition": condition,
        "seed": selected_seed,
        "cases": len(predictions),
        "nonempty_rankings": sum(bool(row["ranks"]) for row in predictions),
        "ledger_siops_version": ledger.siops_version,
    }
    with TemporaryDirectory(prefix=".rcaeval-export-", dir=output.parent) as work:
        stage = Path(work) / "export"
        stage.mkdir()
        (stage / "predictions.jsonl").write_text(
            "".join(json.dumps(row, allow_nan=False) + "\n" for row in predictions),
            encoding="utf-8",
        )
        (stage / "answers.jsonl").write_text(
            "\n".join(exported_answers) + "\n", encoding="utf-8"
        )
        (stage / "export.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )
        if output.exists() or output.is_symlink():
            raise FileExistsError(output)
        stage.rename(output)
    return output / "predictions.jsonl"
