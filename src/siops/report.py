"""Render a portable incident report from public triage artifacts."""

from datetime import datetime
from html import escape
from pathlib import Path

from siops._html_report import table, write_report
from siops.rca.rankers import build_dependencies
from siops.telemetry import Availability, ServiceId, TimeWindow, TraceQuery
from siops.telemetry.replay import ReplayReader
from siops.triage import TriageEntry
from siops.verification import check_call_artifact, evidence_store, read_triage_run


def _service(service: ServiceId) -> str:
    return escape(
        " / ".join(
            part
            for part in (service.environment, service.namespace, service.name)
            if part
        )
    )


def _stamp(value: datetime) -> str:
    return (
        f'<time datetime="{value.isoformat()}">'
        f"{value.date()}<br>{value:%H:%M:%S}.{value.microsecond // 1_000:03d} UTC</time>"
    )


def _topology(case: Path, entry: TriageEntry) -> str:
    bundle = case / "bundle"
    if bundle.is_symlink() or not bundle.is_dir():
        return '<p class="hint">Replay bundle is unavailable.</p>'
    reader = ReplayReader.from_bundle(bundle)
    if reader.incident.incident_id != entry.incident_id:
        raise ValueError("triage entry and bundle identify different incidents")
    traces = reader.get_traces(
        TraceQuery(
            window=TimeWindow(start=entry.alert.detected_at, end=entry.window.end),
            limit=20_000,
        )
    )
    edges = build_dependencies(traces.records)
    counts = (
        f"{len(traces.records):,} spans sampled from the replay bundle."
        if traces.records
        else "The replay window contains no spans."
    )
    if traces.truncated:
        counts += " Span limit reached."
    topology = (
        table(
            ("Caller", "Callee", "Calls"),
            [
                (_service(edge.caller), _service(edge.callee), str(edge.calls))
                for edge in edges
            ],
        )
        if edges
        else '<p class="hint">No cross-service parent links found.</p>'
    )
    return f'<p class="hint">{counts}</p>{topology}'


def _investigation(case: Path, entry: TriageEntry) -> str:
    report = entry.investigation
    if report is None:
        return ""
    store = evidence_store(case / "evidence")
    checked: dict[tuple[ServiceId, str], tuple[str, int]] = {}
    audit = []
    for call in report.calls:
        artifact = call.evidence
        issue = check_call_artifact(store, entry.incident_id, call)
        state = (
            "Verified"
            if issue is None
            else "Missing"
            if issue == "missing"
            else "Unable to verify"
        )
        if artifact is not None:
            citation = (
                "Unable to verify"
                if call.late or call.status != Availability.OK
                else state
            )
            checked[(call.service, artifact.artifact_id)] = (citation, call.number)
        audit.append(
            (
                f'<span id="{entry.incident_id}-call-{call.number}">{call.number}</span>',
                _service(call.service),
                escape(call.signal.value),
                escape(str(call.status)) + (" · late" if call.late else ""),
                f"<code>{escape(artifact.artifact_id)}</code><br><small>{state}</small>"
                if artifact
                else "—",
            )
        )
    rankings = []
    for candidate in report.candidates:
        links = []
        for ref in candidate.evidence:
            state, number = checked.get(
                (candidate.service, ref.artifact_id), ("Missing", 0)
            )
            if state == "Verified":
                links.append(
                    f'<a href="#{entry.incident_id}-call-{number}">Query {number}</a>'
                )
            else:
                links.append(state)
        rankings.append(
            (_service(candidate.service), f"{candidate.score:.3f}", ", ".join(links))
        )
    ranking = (
        table(("Candidate", "Score", "Evidence"), rankings)
        if rankings
        else '<p class="hint">No ranked candidates.</p>'
    )
    outcome = "Abstained" if report.abstained else "Ranked"
    query_table = table(("Query", "Service", "Signal", "Status", "Artifact"), audit)
    return (
        f'<p class="message">{outcome} · {escape(report.policy.value)} · {len(audit)} queries</p>'
        f'<div class="rankings">{ranking}</div>'
        f"<details open><summary>Query ledger</summary>{query_table}</details>"
        f"<details open><summary>Trace dependencies</summary>{_topology(case, entry)}</details>"
    )


def render_triage_report(run_dir: Path, destination: Path) -> Path:
    """Export an offline HTML overview with checksum-backed evidence references."""
    run = read_triage_run(run_dir)
    sections = []
    nav = []
    for entry in run.entries:
        case_id = entry.incident_id
        case = run_dir / case_id
        end = entry.alert.recovered_at
        state = escape(entry.status.replace("_", " ").capitalize())
        nav.append(f'<a href="#{case_id}">{case_id}</a>')
        sections.append(
            f'<section id="{case_id}"><h2>{case_id}</h2>'
            f'<p class="hint">{state} · {_service(entry.alert.service)}</p>'
            '<dl class="meta">'
            f"<div><dt>Detected at</dt><dd>{_stamp(entry.alert.detected_at)}</dd></div>"
            f"<div><dt>Recovered at</dt><dd>{_stamp(end) if end else 'Open'}</dd></div>"
            f"<div><dt>Observation starts</dt><dd>{_stamp(entry.window.start)}</dd></div>"
            f"<div><dt>Observation ends</dt><dd>{_stamp(entry.window.end)}</dd></div>"
            "</dl>"
            f"{_investigation(case, entry)}</section>"
        )
    count = len(sections)
    navigation = f'<nav aria-label="Alerts">{"".join(nav)}</nav>' if nav else ""
    content = "".join(sections) or '<p class="empty">No alerts detected.</p>'
    content_note = (
        '<p class="hint">Content-stripped export. Candidate scores are from the original '
        "investigation. A new replay may produce different results.</p>"
        if (run_dir / "content-stripped.json").is_file()
        else ""
    )
    return write_report(
        destination,
        "SIOps incident report",
        "<header><h1>Incident report</h1>"
        f'<p class="subtitle">{count} {"alert" if count == 1 else "alerts"} · '
        f"{run.failures} consecutive failures to open · {run.recoveries} responses to close</p>"
        f"{content_note}</header>{navigation}{content}",
    )
