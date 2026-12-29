import json
import os
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest

from siops.adapters.rcaeval import load_re2_ob_case
from siops.telemetry import (
    Availability,
    Incident,
    LogQuery,
    LogRecord,
    MetricPoint,
    MetricQuery,
    ServiceId,
    Signal,
    TelemetryReader,
    TimeWindow,
    TraceQuery,
    TraceSpan,
)
from siops.telemetry.bundle import write_incident_bundle
from siops.telemetry.replay import ReplayReader

START = datetime(2027, 1, 4, 10, tzinfo=UTC)
END = START + timedelta(seconds=2)
WINDOW = TimeWindow(start=START, end=END)
SERVICE = ServiceId(name="frontend", namespace="shop", environment="dev")
OTHER = ServiceId(name="frontend", namespace="shop", environment="test")
INCIDENT = Incident(
    incident_id="ob-fixture",
    source="fixture",
    observation_start=START,
    observation_end=END,
    available_signals=(Signal.METRICS, Signal.LOGS),
)
ZERO = MetricPoint(
    service=SERVICE,
    name="cpu",
    value=0,
    source="fixture",
    timestamp=START,
    unit="%",
    attributes={"nested": [None, {"ready": True}]},
)


def test_bundle_round_trips_models_and_scopes_window_filters(tmp_path: Path) -> None:
    later = MetricPoint(
        service=SERVICE,
        name="cpu",
        value=3,
        source="fixture",
        timestamp=START + timedelta(microseconds=1),
    )
    other = MetricPoint(
        service=OTHER, name="cpu", value=5, source="fixture", timestamp=START
    )
    event = LogRecord(
        service=SERVICE, source="fixture", timestamp=START, body="error 100% ('quoted')"
    )
    path = write_incident_bundle(
        tmp_path / "ob-fixture",
        incident=INCIDENT,
        services=[SERVICE, OTHER],
        metrics=iter([other, ZERO, later]),
        logs=[event],
    )
    replay = ReplayReader.from_bundle(path)
    reader: TelemetryReader = replay
    assert replay.incident == INCIDENT
    assert {f.name for f in path.iterdir()} == {
        "manifest.json",
        "services.parquet",
        "metrics.parquet",
        "logs.parquet",
    }
    result = reader.query_metrics(
        MetricQuery(window=WINDOW, service=SERVICE, name="cpu", limit=1)
    )
    assert result.status is Availability.OK and result.truncated
    assert result.records == (ZERO,)
    assert reader.get_services().records == (SERVICE, OTHER)
    assert reader.search_logs(
        LogQuery(window=WINDOW, contains="100% ('quoted')")
    ).records == (event,)
    assert (
        reader.search_logs(LogQuery(window=WINDOW, contains="100_")).status
        is Availability.EMPTY
    )
    assert (
        reader.get_traces(TraceQuery(window=WINDOW)).status is Availability.UNAVAILABLE
    )

    cutoff = (START + timedelta(microseconds=1)).astimezone(
        timezone(timedelta(hours=7))
    )
    bounded = ReplayReader.from_bundle(path, as_of=cutoff)
    assert reader.query_metrics(
        MetricQuery(window=WINDOW, service=SERVICE)
    ).records == (ZERO, later)
    assert bounded.query_metrics(
        MetricQuery(window=WINDOW, service=SERVICE)
    ).records == (ZERO,)
    assert bounded.get_services() == reader.get_services()
    with pytest.raises(ValueError, match="timezone-aware"):
        ReplayReader.from_bundle(path, as_of=START.replace(tzinfo=None))


def test_delay_uses_exclusive_arrival_cutoff_and_composes_with_masks(
    tmp_path: Path,
) -> None:
    boundary = START + timedelta(seconds=1)
    later = ZERO.model_copy(update={"timestamp": boundary, "value": 1.0})
    event = LogRecord(
        service=SERVICE, source="fixture", timestamp=boundary, body="message"
    )
    span = TraceSpan(
        service=SERVICE,
        source="fixture",
        trace_id="trace",
        span_id="span",
        name="operation",
        start=boundary,
        end=END,
    )
    path = write_incident_bundle(
        tmp_path / "delayed",
        incident=INCIDENT.model_copy(update={"available_signals": tuple(Signal)}),
        services=(SERVICE,),
        metrics=(ZERO, later),
        logs=(event,),
        traces=(span,),
    )
    raw = ReplayReader.from_bundle(path)
    metric = MetricQuery(window=WINDOW, limit=1)
    log = LogQuery(window=WINDOW)
    traces = TraceQuery(window=WINDOW)
    delayed = raw.with_delayed_telemetry({Signal.METRICS: 1, Signal.TRACES: 1})
    assert raw.query_metrics(metric).truncated
    assert delayed.query_metrics(metric).records == (ZERO,)
    assert not delayed.query_metrics(metric).truncated
    assert delayed.search_logs(log).records == (event,)
    assert delayed.get_traces(traces).status is Availability.EMPTY
    assert delayed.get_services() == raw.get_services()
    assert (
        delayed.with_delayed_telemetry({Signal.METRICS: 10**50})
        .query_metrics(metric)
        .status
        is Availability.EMPTY
    )
    masked = delayed.with_missing_telemetry(seed=0, percent=100)
    assert masked.query_metrics(metric).status is Availability.UNAVAILABLE
    assert (
        masked.with_delayed_telemetry({}).get_traces(traces).status
        is Availability.UNAVAILABLE
    )
    assert (
        delayed.with_dropped_signals([Signal.LOGS]).search_logs(log).status
        is Availability.UNAVAILABLE
    )
    assert (
        delayed.with_dropped_signals([Signal.LOGS]).get_traces(traces).status
        is Availability.EMPTY
    )
    caught_up = ReplayReader.from_bundle(path, as_of=END + timedelta(seconds=1))
    caught_up = caught_up.with_delayed_telemetry({Signal.METRICS: 1, Signal.TRACES: 1})
    caught_up = caught_up.with_missing_telemetry(seed=0, percent=0)
    assert caught_up.query_metrics(metric).truncated
    assert caught_up.get_traces(traces).records == (span,)
    with pytest.raises(ValueError, match="nonnegative integer seconds"):
        raw.with_delayed_telemetry({Signal.METRICS: True})


def test_empty_stream_stays_empty_and_missing_file_is_unavailable(
    tmp_path: Path,
) -> None:
    path = write_incident_bundle(
        tmp_path / "empty", incident=INCIDENT, services=[], metrics=[], logs=[]
    )
    replay = ReplayReader.from_bundle(path)
    query = MetricQuery(window=WINDOW)
    assert replay.query_metrics(query).status is Availability.EMPTY
    (path / "metrics.parquet").unlink()
    assert replay.query_metrics(query).status is Availability.UNAVAILABLE
    assert replay.search_logs(LogQuery(window=WINDOW)).status is Availability.EMPTY


def test_writer_never_publishes_incomplete_or_overwritten_bundle(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "complete"
    outside = MetricPoint(
        service=SERVICE, name="cpu", value=1, source="fixture", timestamp=END
    )
    with pytest.raises(ValueError, match="outside the observation window"):
        write_incident_bundle(
            destination,
            incident=INCIDENT,
            services=[SERVICE],
            metrics=[outside],
            logs=[],
        )
    assert not list(tmp_path.iterdir())

    write_incident_bundle(
        destination, incident=INCIDENT, services=[SERVICE], metrics=[ZERO], logs=[]
    )
    with pytest.raises(FileExistsError):
        write_incident_bundle(
            destination, incident=INCIDENT, services=[], metrics=[], logs=[]
        )
    assert ReplayReader.from_bundle(destination).query_metrics(
        MetricQuery(window=WINDOW)
    ).records == (ZERO,)


def test_reader_projects_only_public_telemetry_fields(tmp_path: Path) -> None:
    path = write_incident_bundle(
        tmp_path / "ob-fixture",
        incident=INCIDENT,
        services=[SERVICE],
        metrics=[ZERO],
        logs=[],
    )
    metrics = path / "metrics.parquet"
    table = pq.read_table(metrics).append_column(
        "ground_truth", pa.array(["evaluator-label"])
    )
    pq.write_table(table, metrics)

    result = ReplayReader.from_bundle(path).query_metrics(MetricQuery(window=WINDOW))
    assert result.records == (ZERO,)
    assert "evaluator-label" not in result.model_dump_json()


def test_real_re2_ob_bundle_queries_match_the_adapter() -> None:
    source = os.environ.get("SIOPS_RE2_OB_ROOT")
    bundle_root = os.environ.get("SIOPS_RE2_OB_BUNDLES")
    evaluator = os.environ.get("SIOPS_RE2_OB_LABELS")
    if not (source and bundle_root and evaluator):
        pytest.skip("set the local RE2-OB source, bundle root and evaluator index")

    labels_file = Path(evaluator).resolve()
    assert not labels_file.is_relative_to(Path(bundle_root).resolve())
    labels = json.loads(labels_file.read_text())
    assert len(labels) == len({row["id"] for row in labels}) == 90
    for row in labels:
        case = load_re2_ob_case(Path(source) / row["source"], incident_id=row["id"])
        directory = Path(bundle_root) / row["id"]
        assert {p.name for p in directory.iterdir()} == {
            "manifest.json",
            "metrics.parquet",
            "logs.parquet",
            "traces.parquet",
            "services.parquet",
        }
        replay = ReplayReader.from_bundle(directory)
        assert replay.incident == case.incident
        assert row["source"] not in replay.incident.model_dump_json()
        assert replay.get_services() == case.reader.get_services()

        first, last = case.incident.observation_start, case.incident.observation_end
        center = first + (last - first) / 2
        for start, end in (
            (first - timedelta(seconds=1), last + timedelta(seconds=1)),
            (center - timedelta(seconds=60), center),
            (center, center + timedelta(seconds=60)),
        ):
            window = TimeWindow(start=start, end=end)
            metrics = MetricQuery(window=window, name="cpu", limit=13)
            logs = LogQuery(window=window, limit=13)
            spans = TraceQuery(
                window=window, service=ServiceId(name="frontend"), limit=13
            )
            assert replay.query_metrics(metrics) == case.reader.query_metrics(metrics)
            assert replay.search_logs(logs) == case.reader.search_logs(logs)
            assert replay.get_traces(spans) == case.reader.get_traces(spans)
