"""Render a portable incident report from public triage artifacts."""

from collections.abc import Sequence
from datetime import datetime
from html import escape
from pathlib import Path
from re import fullmatch

from siops.agent.evidence import EvidenceStore
from siops.rca.rankers import build_dependencies
from siops.telemetry import ServiceId, TimeWindow, TraceQuery
from siops.telemetry.replay import ReplayReader
from siops.triage import TriageEntry, TriageRun

_STYLE = """
:root{color-scheme:light;--ink:#15313b;--muted:#4d626b;--line:#d8e3e7;--accent:#085d54}
*{box-sizing:border-box}body{margin:0;background:#edf4f4;color:var(--ink);
font:16px/1.55 system-ui,sans-serif}main{max-width:1152px;margin:auto;padding:48px 24px}
header{border-bottom:1px solid var(--line);padding-bottom:22px;margin-bottom:28px}
h1,h2,h3,p,ol{margin:0}h1{font-size:clamp(2rem,7vw,3.2rem);line-height:1.1}
h2{font-size:1.45rem}.subtitle,.hint,small,time{color:var(--muted)}.subtitle{margin-top:10px}
nav{display:flex;flex-wrap:wrap;gap:8px 18px;margin-bottom:18px}a{color:var(--accent)}
section{background:white;border:1px solid var(--line);border-radius:16px;padding:24px;margin:0 0 24px}
.meta{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:8px;margin:18px 0 22px}
dt{font-size:.8rem;color:var(--muted)}dd{margin:0}details{border-top:1px solid var(--line);padding:14px 0}
summary{cursor:pointer;font-weight:650}table{width:100%;border-collapse:collapse;font-size:.92rem}
th,td{text-align:left;padding:8px 9px;border-bottom:1px solid var(--line);vertical-align:top}
.scroll{overflow:auto}code{overflow-wrap:anywhere}.rankings{margin:14px 0 4px}
.message{padding:12px 15px;background:#e9f4f1;border-left:3px solid var(--accent)}
.hint{margin:6px 0}.empty{padding:18px;background:white;border:1px solid var(--line);border-radius:12px}
@media(max-width:600px){main{padding:24px 12px}section{padding:17px}.meta{grid-template-columns:1fr}}
"""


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


def _table(headers: tuple[str, ...], rows: Sequence[tuple[str, ...]]) -> str:
    titles = "".join(f'<th scope="col">{escape(header)}</th>' for header in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{value}</td>" for value in row) + "</tr>" for row in rows
    )
    return f'<div class="scroll"><table><thead><tr>{titles}</tr></thead><tbody>{body}</tbody></table></div>'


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
        _table(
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
    evidence = case / "evidence"
    store = (
        EvidenceStore(evidence)
        if evidence.is_dir() and not evidence.is_symlink()
        else None
    )
    checked: dict[str, tuple[str, int]] = {}
    audit = []
    for call in report.calls:
        artifact = call.evidence
        state = "Missing"
        if artifact is not None and store is not None:
            try:
                store.load(artifact)
                state = "Verified"
            except FileNotFoundError:
                pass
            except (OSError, ValueError):
                state = "Unable to verify"
        if artifact is not None:
            checked[artifact.artifact_id] = (state, call.number)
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
            state, number = checked.get(ref.artifact_id, ("Missing", 0))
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
        _table(("Candidate", "Score", "Evidence"), rankings)
        if rankings
        else '<p class="hint">No ranked candidates.</p>'
    )
    outcome = "Abstained" if report.abstained else "Ranked"
    query_table = _table(("Query", "Service", "Signal", "Status", "Artifact"), audit)
    return (
        f'<p class="message">{outcome} · {escape(report.policy.value)} · {len(audit)} queries</p>'
        f'<div class="rankings">{ranking}</div>'
        f"<details open><summary>Query ledger</summary>{query_table}</details>"
        f"<details open><summary>Trace dependencies</summary>{_topology(case, entry)}</details>"
    )


def render_triage_report(run_dir: Path, destination: Path) -> Path:
    """Export an offline HTML overview with checksum-backed evidence references."""
    summary = run_dir / "triage.json"
    if summary.is_symlink():
        raise ValueError("triage summary must be a local file")
    run = TriageRun.model_validate_json(summary.read_bytes())
    sections = []
    nav = []
    for index, entry in enumerate(run.entries, 1):
        case_id = entry.incident_id
        if (
            fullmatch(r"alert-[0-9]{4,}", case_id) is None
            or case_id != f"alert-{index:04d}"
        ):
            raise ValueError("invalid triage incident ID")
        case = run_dir / case_id
        if case.is_symlink():
            raise ValueError("triage incident must be a local directory")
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
    with destination.open("x", encoding="utf-8") as output:
        output.write(
            '<!doctype html><html lang="en"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            "<title>SIOps incident report</title>"
            '<meta http-equiv="Content-Security-Policy" '
            "content=\"default-src 'none'; style-src 'unsafe-inline'\">"
            f"<style>{_STYLE}</style><main><header><h1>Incident report</h1>"
            f'<p class="subtitle">{count} {"alert" if count == 1 else "alerts"} · '
            f"{run.failures} consecutive failures to open · {run.recoveries} responses to close</p>"
            f"</header>{navigation}{content}</main></html>\n"
        )
    return destination
