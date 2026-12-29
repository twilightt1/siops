"""Render directed trace neighborhoods with stable, escaped service identities."""

from siops.rca.rankers import Dependency
from siops.report_topology import dependency_graph
from siops.telemetry import ServiceId


def test_focus_links_support_cycles_and_distinguish_namespaces() -> None:
    upstream = ServiceId(name="checkout", namespace="store")
    focus = ServiceId(name="checkout", namespace="worker")
    downstream = ServiceId(name="item <api>", environment="dev")
    graph = dependency_graph(
        (
            Dependency(upstream, focus, 2),
            Dependency(focus, downstream, 1),
            Dependency(downstream, focus, 3),
        ),
        "alert-0001",
        (focus,),
    )
    assert graph.count('name="trace-alert-0001"') == 3
    assert graph.count('name="trace-alert-0001" open') == 1
    assert "open><summary>worker / checkout</summary>" in graph
    focused = graph.split("</details>", 1)[0]
    box = focused.index("Selected service")
    assert "store / checkout" in focused[:box]
    assert "dev / item &lt;api&gt;" in focused[:box]
    assert "dev / item &lt;api&gt;" in focused[box:]
    assert "All observed edges (3)" in graph
    assert "item <api>" not in graph
