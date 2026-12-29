"""Render an offline summary of benchmark scores without opening raw data."""

from collections import defaultdict
from html import escape
from pathlib import Path

from siops._html_report import table, write_report
from siops.benchmark import (
    BenchmarkEvaluation,
    BenchmarkRunInfo,
    BenchmarkSummary,
    PairedComparison,
    ReplayCondition,
)

_STYLE = """
header h1{max-width:20ch}
header .hint{max-width:66ch}
:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
nav a{font-weight:600;text-underline-offset:4px}
section:target{border-color:var(--accent)}
.condition-heading{border-left:4px solid var(--accent);padding-left:12px;margin-bottom:14px}
h3{font-size:1rem;margin:20px 0 5px}
td:not(:first-child),th:not(:first-child){text-align:right;font-variant-numeric:tabular-nums}
td:not(:first-child){white-space:nowrap}
.score-cell meter{display:block;width:72px;height:9px;margin:3px 0 0 auto;accent-color:var(--accent)}
.score-cell meter::-webkit-meter-bar{background:var(--line);border:0}
.score-cell meter::-webkit-meter-optimum-value{background:var(--accent)}
details{margin-top:18px}
@media(max-width:600px){
th,td{padding:8px}
.scroll th:first-child,.scroll td:first-child{position:sticky;left:0;background:#fff;z-index:1}
}
"""


def _percentage(value: float | None) -> str:
    return "—" if value is None else f"{value:.1%}"


def _definition(label: str, value: str) -> str:
    return f"<div><dt>{label}</dt><dd>{escape(value)}</dd></div>"


def _run_header(run: BenchmarkRunInfo) -> str:
    rows = (
        ("Incidents", f"{run.cases:,}"),
        ("Window limit per side", f"{run.window_seconds:g} s"),
        (
            "Default agent budget per replay",
            f"{run.queries:,} queries / {run.timeout_seconds:g} s",
        ),
        ("Prediction version", run.siops_version),
    )
    return '<dl class="meta">' + "".join(_definition(*row) for row in rows) + "</dl>"


def _model_table(run: BenchmarkRunInfo) -> str:
    models = table(
        ("Arm", "Local model", "Digest"),
        [
            (escape(arm), escape(model.name), f"<code>{escape(model.digest)}</code>")
            for arm, model in sorted(run.models.items())
        ],
        label="Local models",
    )
    return f"<details><summary>Local models</summary>{models}</details>"


def _quality(summaries: list[BenchmarkSummary], condition: str) -> str:
    rows = []
    for summary in summaries:
        operational = (
            f'<span class="score-cell">{_percentage(summary.operational_top1)}'
            f'<meter aria-hidden="true" min="0" max="1" value="{summary.operational_top1}"></meter></span>'
        )
        rows.append(
            (
                escape(summary.arm),
                f"{summary.observations:,}",
                _percentage(summary.top1),
                _percentage(summary.top3),
                _percentage(summary.top5),
                f"{summary.mrr:.3f}",
                operational,
                _percentage(summary.coverage),
                _percentage(summary.selective_accuracy),
            )
        )
    return table(
        (
            "Arm",
            "Rows",
            "Top-1",
            "Top-3",
            "Top-5",
            "MRR",
            "Operational Top-1",
            "Coverage",
            "Accuracy when answered",
        ),
        rows,
        label=f"Ranking results for {condition}",
    )


def _cost(summaries: list[BenchmarkSummary], condition: str) -> str:
    rows = []
    model_rows = []
    for summary in summaries:
        cost = summary.cost
        rows.append(
            (
                escape(summary.arm),
                f"{summary.queries:,}",
                f"{cost.records:,}",
                f"{cost.empty:,}",
                f"{cost.unavailable:,}",
                f"{cost.errors:,}",
                f"{cost.late:,}",
                f"{summary.median_seconds:.3f} s",
            )
        )
        usage = summary.model_usage
        if usage is not None:
            outcomes = ", ".join(
                f"{escape(name)} {value:,}"
                for name, value in sorted(usage.outcomes.items())
            )
            model_rows.append(
                (
                    escape(summary.arm),
                    f"{usage.prompt_tokens:,}",
                    f"{usage.completion_tokens:,}",
                    outcomes,
                )
            )
    costs = table(
        (
            "Arm",
            "Queries",
            "Records",
            "Empty",
            "Unavailable",
            "Errors",
            "Late",
            "Median / run",
        ),
        rows,
        label=f"Query cost for {condition}",
    )
    tokens = (
        "<h3>Local model usage</h3>"
        + table(
            ("Arm", "Prompt tokens", "Completion tokens", "Outcomes"),
            model_rows,
            label=f"Local model usage for {condition}",
        )
        if model_rows
        else ""
    )
    return f"<details><summary>Cost and model usage</summary>{costs}{tokens}</details>"


def _transitions(comparisons: list[PairedComparison], condition: str) -> str:
    rows = []
    for item in comparisons:
        bound = item.top1_interval_95
        interval = "—"
        leave_one_out = "—"
        if bound is not None:
            interval = f"[{bound.lower * 100:+.1f}, {bound.upper * 100:+.1f}] pp"
            interval += f"<br><small>{bound.groups:,} groups</small>"
            leave_one_out = (
                f"[{bound.leave_one_group_out_min * 100:+.1f}, "
                f"{bound.leave_one_group_out_max * 100:+.1f}] pp"
            )
        rows.append(
            (
                f"{escape(item.baseline)} → {escape(item.challenger)}",
                f"{item.delta_top1 * 100:+.1f} pp",
                interval,
                leave_one_out,
                f"{item.correct_to_incorrect:,} ({len(item.harmed_cases):,})",
                f"{item.incorrect_to_correct:,} ({len(item.rescued_cases):,})",
            )
        )
    changes = table(
        (
            "Comparison",
            "Δ Top-1",
            "95% interval",
            "Leave-one-group-out range",
            "Correct → wrong (cases)",
            "Wrong → correct (cases)",
        ),
        rows,
        label=f"Paired transitions for {condition}",
    )
    return f"<details><summary>Paired changes</summary>{changes}</details>"


def _condition_metadata(condition: ReplayCondition, default_queries: int) -> str:
    seeds = ", ".join(str(seed) for seed in condition.seeds)
    dropped = ", ".join(signal.value for signal in condition.drop) or "None"
    delays = ", ".join(
        f"{signal.value} {seconds:,} s"
        for signal, seconds in sorted(condition.delay_seconds.items())
    )
    return (
        '<dl class="meta">'
        + _definition("Requested mask", f"{condition.mask_percent}%")
        + _definition("Mask mode", condition.mask_mode.value)
        + _definition("Seeds", seeds)
        + _definition("Dropped modalities", dropped)
        + (_definition("Simulated arrival delay", delays) if delays else "")
        + _definition(
            "Agent query budget", f"{condition.query_budget(default_queries):,}"
        )
        + "</dl>"
    )


def render_benchmark_report(evaluation: BenchmarkEvaluation, destination: Path) -> Path:
    """Render aggregate metrics, query costs and paired outcomes as standalone HTML."""
    summaries: dict[str, list[BenchmarkSummary]] = defaultdict(list)
    comparisons: dict[str, list[PairedComparison]] = defaultdict(list)
    for summary in evaluation.summaries:
        summaries[summary.condition].append(summary)
    if not summaries:
        raise ValueError("benchmark scores contain no summaries")
    for comparison in evaluation.comparisons:
        comparisons[comparison.condition].append(comparison)
    run = evaluation.run
    conditions = {item.name: item for item in run.conditions} if run else {}
    arms = {item.arm for item in evaluation.summaries}
    arm_count = f"{len(arms):,} {'arm' if len(arms) == 1 else 'arms'}"
    condition_count = f"{len(summaries):,} replay {'condition' if len(summaries) == 1 else 'conditions'}"
    header = (
        "<header><h1>Benchmark results</h1>"
        f'<p class="subtitle">{arm_count} across {condition_count}</p>'
        '<p class="hint">Rows are incident–seed pairs. Operational Top-1 counts abstentions as misses.</p>'
        + (_run_header(run) if run else "")
        + (_model_table(run) if run and run.models else "")
        + "</header>"
    )
    links = "".join(
        f'<a href="#condition-{escape(name)}">{escape(name)}</a>' for name in summaries
    )
    sections = []
    for name, rows in summaries.items():
        metadata = (
            _condition_metadata(conditions[name], run.queries)
            if run is not None and name in conditions
            else ""
        )
        paired = _transitions(comparisons[name], name) if comparisons[name] else ""
        sections.append(
            f'<section id="condition-{escape(name)}"><h2 class="condition-heading">{escape(name)}</h2>'
            f"{metadata}{_quality(rows, name)}{_cost(rows, name)}{paired}</section>"
        )
    return write_report(
        destination,
        "SIOps benchmark results",
        f'{header}<nav aria-label="Replay conditions">{links}</nav>{"".join(sections)}',
        extra_style=_STYLE,
    )
