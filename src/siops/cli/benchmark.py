"""Replay benchmark manifests and score predictions from separate labels."""

from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from siops.agent.reasoning import ModelCallError, ModelIdentityError
from siops.benchmark import (
    BenchmarkEvaluation,
    BenchmarkGroups,
    BenchmarkLabels,
    BenchmarkManifest,
    PredictionLedger,
    score_benchmark,
)
from siops.benchmark_detection import TriageLabels, score_triage_runs
from siops.benchmark_prepare import (
    RCAEvalCaseMap,
    RCAEvalDataset,
    prepare_rcaeval_benchmark,
)
from siops.benchmark_rcaeval import ExportRanking, export_rcaeval_predictions
from siops.benchmark_rcaeval_source import (
    DEFAULT_RCAEVAL_REVISION,
    fetch_rcaeval_source,
)
from siops.benchmark_report import render_benchmark_report
from siops.benchmark_selective import risk_coverage
from siops.benchmark_triage import prepare_triage_benchmark
from siops.benchmark_verification import verify_benchmark_evidence
from siops.verification import read_triage_run

app = typer.Typer(help="Replay and score known-incident RCA benchmarks.")


@app.command("fetch-rcaeval")
def fetch_rcaeval(
    output: Annotated[
        Path, typer.Argument(help="New evaluator-side source directory.")
    ],
    dataset: Annotated[
        RCAEvalDataset, typer.Option(help="RCAEval cohort to download.")
    ],
    revision: Annotated[
        str, typer.Option(help="Full Hugging Face dataset commit SHA.")
    ] = DEFAULT_RCAEVAL_REVISION,
    limit: Annotated[
        int | None,
        typer.Option(min=1, help="Case limit for a quick installation check."),
    ] = None,
    jobs: Annotated[int, typer.Option(min=1)] = 4,
) -> None:
    """Fetch a pinned public RCAEval cohort and verify its source files."""
    try:
        receipt = fetch_rcaeval_source(
            output, dataset=dataset, revision=revision, limit=limit, jobs=jobs
        )
    except (OSError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from None
    typer.echo(
        f"{output} ({len(receipt.cases):,} verified cases at {receipt.revision})"
    )


@app.command("prepare-rcaeval")
def prepare_rcaeval(
    source: Annotated[
        Path, typer.Argument(help="Directory of extracted RCAEval Parquet cases.")
    ],
    output: Annotated[
        Path, typer.Argument(help="New benchmark directory outside the case root.")
    ],
    dataset: Annotated[RCAEvalDataset, typer.Option(help="RCAEval cohort to prepare.")],
    window_seconds: Annotated[int, typer.Option(min=1, max=315_360_000)] = 60,
    jobs: Annotated[int, typer.Option(min=1)] = 1,
    case_map: Annotated[
        Path | None,
        typer.Option(
            help="Evaluator case map to reuse opaque IDs and the same inputs."
        ),
    ] = None,
) -> None:
    """Export opaque Incident Bundles and separate evaluator labels."""
    try:
        index = (
            RCAEvalCaseMap.model_validate_json(case_map.read_bytes())
            if case_map is not None
            else None
        )
        prepare_rcaeval_benchmark(
            source,
            output,
            dataset=dataset,
            window_seconds=window_seconds,
            jobs=jobs,
            case_map=index,
        )
    except ModuleNotFoundError as error:
        if error.name != "pyarrow":
            raise
        typer.echo(
            "Install SIOps with the telemetry extra to prepare RCAEval bundles.",
            err=True,
        )
        raise typer.Exit(1) from None
    except (OSError, OverflowError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from None
    typer.echo(str(output / "benchmark.json"))


@app.command("prepare-triage")
def prepare_triage(
    output: Annotated[Path, typer.Argument(help="New directory for benchmark inputs.")],
    runs: Annotated[
        list[Path],
        typer.Argument(help="One or more saved triage or watch directories."),
    ],
) -> None:
    """Prepare completed alert bundles for known-incident benchmark replay."""
    try:
        prepare_triage_benchmark(runs, output)
    except (OSError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from None
    typer.echo(output / "benchmark.json")


@app.command()
def predict(
    manifest: Annotated[Path, typer.Argument(help="Label-free benchmark manifest.")],
    bundles: Annotated[
        Path, typer.Argument(help="Root containing bundles by case ID.")
    ],
    output: Annotated[
        Path, typer.Argument(help="New directory for predictions and evidence.")
    ],
    ollama_port: Annotated[
        int, typer.Option(min=1, max=65535, help="Port on 127.0.0.1 for model arms.")
    ] = 11434,
) -> None:
    """Replay the same case and telemetry conditions for each arm."""
    try:
        from siops.benchmark_replay import predict_benchmark
    except ModuleNotFoundError as error:
        if error.name not in {"duckdb", "pyarrow"}:
            raise
        typer.echo(
            "Install SIOps with the telemetry extra to run benchmark replay.", err=True
        )
        raise typer.Exit(1) from None
    try:
        spec = BenchmarkManifest.model_validate_json(manifest.read_bytes())
        predict_benchmark(spec, bundles, output, ollama_port=ollama_port)
    except ModuleNotFoundError as error:
        if error.name == "sklearn":
            message = "Install SIOps[lab] to use Isolation Forest."
        elif error.name in {"langgraph", "langsmith"}:
            message = "Install SIOps with the agent extra to replay model arms."
        else:
            raise
        typer.echo(message, err=True)
        raise typer.Exit(1) from None
    except ValidationError as error:
        for problem in error.errors(
            include_input=False, include_context=False, include_url=False
        ):
            location = ".".join(map(str, problem["loc"])) or "input"
            typer.echo(f"{location}: {problem['msg']}", err=True)
        raise typer.Exit(1) from None
    except (OSError, ValueError, ModelCallError, ModelIdentityError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from None
    typer.echo(str(output / "predictions.json"))


@app.command()
def verify(
    run: Annotated[Path, typer.Argument(help="Run directory from benchmark predict.")],
) -> None:
    """Check the saved agent query artifacts and candidate citations."""
    try:
        result = verify_benchmark_evidence(run)
    except (OSError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from None
    typer.echo(result.model_dump_json(indent=2))
    if result.status == "failed":
        raise typer.Exit(1)


@app.command()
def score(
    predictions: Annotated[Path, typer.Argument(help="Ledger from benchmark predict.")],
    labels: Annotated[Path, typer.Argument(help="Evaluator-only service labels.")],
    groups: Annotated[
        Path | None, typer.Option(help="Evaluator-only case group assignments.")
    ] = None,
    bootstrap_resamples: Annotated[int, typer.Option(min=2)] = 2_000,
    bootstrap_seed: Annotated[int, typer.Option()] = 0,
) -> None:
    """Emit quality, cost and paired outcomes without reading telemetry."""
    try:
        ledger = PredictionLedger.model_validate_json(predictions.read_bytes())
        truth = BenchmarkLabels.model_validate_json(labels.read_bytes())
        assignments = (
            BenchmarkGroups.model_validate_json(groups.read_bytes())
            if groups is not None
            else None
        )
        result = score_benchmark(
            ledger,
            truth,
            groups=assignments,
            bootstrap_resamples=bootstrap_resamples,
            bootstrap_seed=bootstrap_seed,
        )
    except (OSError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from None
    typer.echo(result.model_dump_json(indent=2))


@app.command("score-triage")
def score_triage(
    runs: Annotated[Path, typer.Argument(help="Root with saved runs by evaluator ID.")],
    labels: Annotated[
        Path, typer.Argument(help="Evaluator-only monitor and incident windows.")
    ],
) -> None:
    """Score detection, alert delay, and RCA from saved triage summaries."""
    try:
        truth = TriageLabels.model_validate_json(labels.read_bytes())
        summaries = {item.id: read_triage_run(runs / item.id) for item in truth.runs}
        score = score_triage_runs(summaries, truth)
    except (OSError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from None
    typer.echo(score.model_dump_json(indent=2))


@app.command("report")
def report_benchmark(
    scores: Annotated[Path, typer.Argument(help="JSON output from benchmark score.")],
    output: Annotated[Path, typer.Argument(help="Path to a new HTML report.")],
) -> None:
    """Render quality, query cost and paired changes in a portable HTML report."""
    try:
        evaluation = BenchmarkEvaluation.model_validate_json(scores.read_bytes())
        render_benchmark_report(evaluation, output)
    except (OSError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from None
    typer.echo(output)


@app.command("risk-coverage")
def score_risk_coverage(
    predictions: Annotated[Path, typer.Argument(help="Ledger from benchmark predict.")],
    labels: Annotated[Path, typer.Argument(help="Evaluator-only service labels.")],
    arm: Annotated[str, typer.Option(help="Deterministic agent arm to score.")],
    condition: Annotated[str, typer.Option(help="Replay condition to score.")],
    threshold: Annotated[
        list[float] | None,
        typer.Option(help="Score margin to evaluate. Repeat to check several."),
    ] = None,
) -> None:
    """Measure selective risk as the minimum score margin increases."""
    try:
        ledger = PredictionLedger.model_validate_json(predictions.read_bytes())
        truth = BenchmarkLabels.model_validate_json(labels.read_bytes())
        result = risk_coverage(
            ledger, truth, arm=arm, condition=condition, thresholds=threshold or ()
        )
    except (OSError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from None
    typer.echo(result.model_dump_json(indent=2))


@app.command("export-rcaeval")
def export_rcaeval(
    predictions: Annotated[Path, typer.Argument(help="SIOps prediction ledger.")],
    case_map: Annotated[Path, typer.Argument(help="Private map from prepare-rcaeval.")],
    answers: Annotated[
        Path, typer.Argument(help="Answers JSONL from the official RCAEval export.")
    ],
    output: Annotated[
        Path, typer.Argument(help="New evaluator-side export directory.")
    ],
    arm: Annotated[str, typer.Option(help="Benchmark arm to export.")],
    condition: Annotated[str, typer.Option(help="Replay condition to export.")],
    seed: Annotated[
        int | None, typer.Option(help="Required when the condition has several seeds.")
    ] = None,
    ranking: Annotated[
        ExportRanking,
        typer.Option(help="Choose whether to count rankings from abstained cases."),
    ] = ExportRanking.OPERATIONAL,
) -> None:
    """Write one matched cohort for the official RCAEval scorer."""
    try:
        ledger = PredictionLedger.model_validate_json(predictions.read_bytes())
        index = RCAEvalCaseMap.model_validate_json(case_map.read_bytes())
        target = export_rcaeval_predictions(
            ledger,
            index,
            answers,
            output,
            arm=arm,
            condition=condition,
            seed=seed,
            ranking=ranking,
        )
    except (OSError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from None
    typer.echo(str(target))
