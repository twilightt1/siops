import os
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from siops.telemetry import (
    Availability,
    Incident,
    LogQuery,
    LogRecord,
    MetricPoint,
    MetricQuery,
    ServiceId,
    Signal,
    TimeWindow,
    TraceQuery,
)
from siops.telemetry.bundle import write_incident_bundle
from siops.telemetry.missing import MaskMode, sample_missing_cells
from siops.telemetry.replay import ReplayReader

START = datetime(2027, 1, 4, 10, tzinfo=UTC)
END = START + timedelta(seconds=2)
WINDOW = TimeWindow(start=START, end=END)
FIRST = ServiceId(name="frontend", namespace="shop", environment="dev")
SECOND = ServiceId(name="frontend", namespace="shop", environment="test")
SEEDS = (4101, 4102, 4103, 4104, 4105)


def test_mask_is_seeded_per_incident_and_independent_of_inventory_order() -> None:
    def sample(
        services: list[ServiceId], incident_id: str = "ob-mask", seed: int = 4104
    ) -> tuple[tuple[ServiceId, Signal], ...]:
        return sample_missing_cells(services, incident_id=incident_id, seed=seed)

    assert (
        sample([FIRST, SECOND])
        == sample([SECOND, FIRST, SECOND])
        == ((FIRST, Signal.METRICS),)
    )
    assert sample([FIRST, SECOND], seed=4105) == ((SECOND, Signal.METRICS),)
    assert sample([FIRST, SECOND], incident_id="ob-other") != sample([FIRST, SECOND])


def test_clustered_mask_preserves_cell_budget_and_concentrates_outages() -> None:
    services = [FIRST, SECOND, ServiceId(name="payments"), ServiceId(name="shipping")]
    for percent in (0, 10, 30, 40, 50, 99, 100):
        for seed in SEEDS:
            cells = sample_missing_cells(
                services, incident_id="ob-mask", seed=seed, percent=percent
            )
            clustered = sample_missing_cells(
                services,
                incident_id="ob-mask",
                seed=seed,
                percent=percent,
                mode=MaskMode.SERVICE_CLUSTERED,
            )
            assert len(set(clustered)) == len(cells) == percent * 12 // 100
            assert clustered == sample_missing_cells(
                [*reversed(services), FIRST],
                incident_id="ob-mask",
                seed=seed,
                percent=percent,
                mode=MaskMode.SERVICE_CLUSTERED,
            )
            full, remainder = divmod(len(cells), len(Signal))
            assert sorted(Counter(service for service, _ in clustered).values()) == (
                ([remainder] if remainder else []) + [len(Signal)] * full
            )


@pytest.mark.parametrize("percent", [-1, 101, True])
def test_invalid_mask_pct_is_rejected(percent: int) -> None:
    with pytest.raises(ValueError, match="percent"):
        sample_missing_cells([FIRST], incident_id="ob-mask", seed=4101, percent=percent)


def test_replay_masks_before_query_limits_and_preserves_bundle_and_cutoff(
    tmp_path: Path,
) -> None:
    incident = Incident(
        incident_id="ob-mask",
        observation_start=START,
        observation_end=END,
        source="fixture",
        available_signals=(Signal.METRICS, Signal.LOGS),
    )
    points = [
        MetricPoint(
            service=service, source="fixture", name="cpu", value=value, timestamp=time
        )
        for service, value, time in (
            (FIRST, 0, START),
            (SECOND, 2, START),
            (SECOND, 3, START + timedelta(seconds=1)),
        )
    ]
    event = LogRecord(
        service=FIRST, source="fixture", timestamp=START, body="visible log"
    )
    bundle = write_incident_bundle(
        tmp_path / "ob-mask",
        incident=incident,
        services=[SECOND, FIRST],
        metrics=points,
        logs=[event],
    )
    saved = {p.name: p.read_bytes() for p in bundle.iterdir()}
    original = ReplayReader.from_bundle(bundle)
    variant = original.with_missing_telemetry(seed=4104)
    assert (
        variant.query_metrics(MetricQuery(window=WINDOW, service=FIRST)).status
        is Availability.UNAVAILABLE
    )
    assert variant.query_metrics(
        MetricQuery(window=WINDOW, service=SECOND)
    ) == original.query_metrics(MetricQuery(window=WINDOW, service=SECOND))
    limited = variant.query_metrics(MetricQuery(window=WINDOW, limit=1))
    assert limited.records == (points[1],) and limited.truncated
    assert variant.search_logs(LogQuery(window=WINDOW)).records == (event,)
    assert variant.get_services() == original.get_services()
    assert original.query_metrics(MetricQuery(window=WINDOW)).records == tuple(points)

    cutoff = START + timedelta(seconds=1)
    bounded = ReplayReader.from_bundle(bundle, as_of=cutoff).with_missing_telemetry(
        seed=4104
    )
    assert bounded.query_metrics(MetricQuery(window=WINDOW)).records == (points[1],)
    invisible = original.with_missing_telemetry(seed=4104, percent=100)
    assert (
        invisible.query_metrics(MetricQuery(window=WINDOW)).status
        is Availability.UNAVAILABLE
    )
    assert (
        invisible.search_logs(LogQuery(window=WINDOW)).status
        is Availability.UNAVAILABLE
    )
    assert (
        invisible.get_traces(TraceQuery(window=WINDOW)).status
        is Availability.UNAVAILABLE
    )
    assert invisible.get_services() == original.get_services()
    dropped = variant.with_dropped_signals([Signal.LOGS]).with_missing_telemetry(
        seed=4104
    )
    assert (
        dropped.search_logs(LogQuery(window=WINDOW)).status is Availability.UNAVAILABLE
    )
    assert (
        dropped.query_metrics(MetricQuery(window=WINDOW, service=FIRST)).status
        is Availability.UNAVAILABLE
    )
    assert dropped.get_services() == original.get_services()
    zero = variant.with_missing_telemetry(seed=4104, percent=0)
    assert zero.query_metrics(MetricQuery(window=WINDOW)) == original.query_metrics(
        MetricQuery(window=WINDOW)
    )
    clustered = original.with_missing_telemetry(
        seed=4104, percent=50, mode=MaskMode.SERVICE_CLUSTERED
    )
    hidden, *_ = sample_missing_cells(
        (FIRST, SECOND),
        incident_id="ob-mask",
        seed=4104,
        percent=50,
        mode=MaskMode.SERVICE_CLUSTERED,
    )
    assert clustered.get_services() == original.get_services()
    assert clustered.query_metrics(MetricQuery(window=WINDOW)).records == tuple(
        point for point in points if point.service != hidden[0]
    )
    assert (
        clustered.query_metrics(MetricQuery(window=WINDOW, service=hidden[0])).status
        is Availability.UNAVAILABLE
    )
    assert (
        clustered.search_logs(LogQuery(window=WINDOW, service=hidden[0])).status
        is Availability.UNAVAILABLE
    )
    assert {p.name: p.read_bytes() for p in bundle.iterdir()} == saved


def test_real_re2_ob_seeded_variants() -> None:
    configured = os.environ.get("SIOPS_RE2_OB_BUNDLES")
    if not configured:
        pytest.skip("set SIOPS_RE2_OB_BUNDLES to exercise all 90 saved bundles")
    bundles = sorted(Path(configured).glob("ob-*"))
    assert len(bundles) == 90
    for directory in bundles:
        reader = ReplayReader.from_bundle(directory)
        window = TimeWindow(
            start=reader.incident.observation_start, end=reader.incident.observation_end
        )
        inventory = reader.get_services().records
        for seed in SEEDS:
            cells = sample_missing_cells(
                inventory, incident_id=reader.incident.incident_id, seed=seed
            )
            assert (
                len(cells)
                == len(set(cells))
                == 30 * len(inventory) * len(Signal) // 100
            )
            assert cells == sample_missing_cells(
                reversed(inventory), incident_id=reader.incident.incident_id, seed=seed
            )
            variant = reader.with_missing_telemetry(seed=seed)
            for service, signal in cells:
                if signal is Signal.METRICS:
                    assert (
                        variant.query_metrics(
                            MetricQuery(window=window, service=service, limit=1)
                        ).status
                        is Availability.UNAVAILABLE
                    )
                elif signal is Signal.LOGS:
                    assert (
                        variant.search_logs(
                            LogQuery(window=window, service=service, limit=1)
                        ).status
                        is Availability.UNAVAILABLE
                    )
                else:
                    assert (
                        variant.get_traces(
                            TraceQuery(window=window, service=service, limit=1)
                        ).status
                        is Availability.UNAVAILABLE
                    )

            open_metrics = next(
                service
                for service in inventory
                if (service, Signal.METRICS) not in cells
            )
            open_logs = next(
                service for service in inventory if (service, Signal.LOGS) not in cells
            )
            open_traces = next(
                service
                for service in inventory
                if (service, Signal.TRACES) not in cells
            )
            metric = MetricQuery(window=window, service=open_metrics, limit=2)
            log = LogQuery(window=window, service=open_logs, limit=2)
            trace = TraceQuery(window=window, service=open_traces, limit=2)
            assert variant.query_metrics(metric) == reader.query_metrics(metric)
            assert variant.search_logs(log) == reader.search_logs(log)
            assert variant.get_traces(trace) == reader.get_traces(trace)
            unscoped = variant.query_metrics(MetricQuery(window=window, limit=3))
            assert unscoped.status is Availability.OK
            assert all(
                (point.service, Signal.METRICS) not in cells
                for point in unscoped.records
            )
