"""Render a script-free view of observed trace dependencies."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from html import escape

from siops._html_report import table
from siops.rca.rankers import Dependency, service_key
from siops.telemetry import ServiceId

TOPOLOGY_STYLE = """
.trace-services{margin:12px 0 16px;border:1px solid var(--line);border-radius:12px}
.trace-service{padding:0}
.trace-service:first-child{border-top:0}
.trace-service>summary{padding:10px 14px;overflow-wrap:anywhere}
.trace-service[open]>summary{color:var(--accent)}
.trace-neighborhood{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,.7fr)
 minmax(0,1fr);align-items:stretch;gap:12px;padding:0 14px 14px}
.trace-lane{min-width:0;border:1px solid var(--line);border-radius:10px;padding:10px}
.trace-lane p{font-size:.85rem;font-weight:650;margin:0 0 6px}
.trace-lane ul{display:grid;gap:8px;padding:0;margin:0;list-style:none}
.trace-edge{display:flex;align-items:center;gap:8px;min-width:0}
.trace-edge a{flex:1;min-width:0;overflow-wrap:anywhere}
.trace-edge small{flex:none;text-align:center;white-space:nowrap}
.trace-callees .trace-edge small{order:-1}
.trace-arrow{display:block;line-height:1;color:var(--accent);font-size:1.15rem}
.trace-focus{background:#e9f4f1;border-color:#b6d5cd;overflow-wrap:anywhere}
.trace-focus strong{display:block}
.trace-neighborhood:target,.trace-neighborhood:focus-visible{outline:2px solid var(--accent)}
@media(max-width:640px){
 .trace-neighborhood{grid-template-columns:minmax(0,1fr)}
 .trace-edge{flex-wrap:wrap}
}
"""


def service_label(service: ServiceId) -> str:
    """Return a display label that preserves distinct service identities."""
    return escape(
        " / ".join(
            part
            for part in (service.environment, service.namespace, service.name)
            if part
        )
    )


def _lane(
    title: str,
    neighbors: list[tuple[ServiceId, int]],
    targets: Mapping[ServiceId, str],
) -> str:
    parts = []
    for service, count in neighbors:
        calls = "call" if count == 1 else "calls"
        parts.append(
            f'<li class="trace-edge"><a href="#{targets[service]}">{service_label(service)}</a>'
            f'<small>{count:,} {calls}<span class="trace-arrow" aria-hidden="true">→</span></small></li>'
        )
    content = f"<ul>{''.join(parts)}</ul>" if parts else "<small>None observed</small>"
    return (
        f'<div class="trace-lane trace-{title.lower()}"><p>{title}</p>{content}</div>'
    )


def dependency_graph(
    edges: tuple[Dependency, ...],
    incident_id: str,
    preferred: Iterable[ServiceId],
) -> str:
    """Show each service's direct callers and callees, with an exact edge table."""
    if not edges:
        return '<p class="hint">No cross-service parent links found.</p>'

    callers: defaultdict[ServiceId, list[tuple[ServiceId, int]]] = defaultdict(list)
    callees: defaultdict[ServiceId, list[tuple[ServiceId, int]]] = defaultdict(list)
    for edge in edges:
        callers[edge.callee].append((edge.caller, edge.calls))
        callees[edge.caller].append((edge.callee, edge.calls))
    services = sorted(callers.keys() | callees.keys(), key=service_key)
    targets = {
        service: f"{escape(incident_id)}-trace-{index}"
        for index, service in enumerate(services, 1)
    }
    focus = next((service for service in preferred if service in targets), None)
    if focus is None:
        focus = max(
            services, key=lambda service: len(callers[service]) + len(callees[service])
        )
    group = f"trace-{escape(incident_id)}"
    sections = []
    for service in (focus, *(service for service in services if service != focus)):
        label = service_label(service)
        opened = " open" if service == focus else ""
        sections.append(
            f'<details class="trace-service" name="{group}"{opened}><summary>{label}</summary>'
            f'<div class="trace-neighborhood" id="{targets[service]}" tabindex="-1">'
            f"{_lane('Callers', callers[service], targets)}"
            f'<div class="trace-lane trace-focus"><p>Selected service</p><strong>{label}</strong></div>'
            f"{_lane('Callees', callees[service], targets)}"
            "</div></details>"
        )
    edge_table = table(
        ("Caller", "Callee", "Calls"),
        [
            (
                f'<a href="#{targets[edge.caller]}">{service_label(edge.caller)}</a>',
                f'<a href="#{targets[edge.callee]}">{service_label(edge.callee)}</a>',
                f"{edge.calls:,}",
            )
            for edge in edges
        ],
        label="All observed trace edges",
    )
    return (
        f'<div class="trace-services">{"".join(sections)}</div>'
        f"<details><summary>All observed edges ({len(edges):,})</summary>{edge_table}</details>"
    )
