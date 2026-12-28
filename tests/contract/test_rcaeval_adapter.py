import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest

from siops.adapters.rcaeval import (
    export_re2_ob_bundle,
    export_re2_ss_bundle,
    export_re3_ss_bundle,
    load_re2_ob_case,
    load_re2_ss_case,
    load_re3_ss_case,
    read_re2_ob_ground_truth,
    read_re2_ss_ground_truth,
    read_re3_ss_ground_truth,
)
from siops.telemetry import (
    Availability,
    LogQuery,
    MetricQuery,
    ServiceId,
    Signal,
    TimeWindow,
    TraceQuery,
)
from siops.telemetry.replay import ReplayReader

MARKER = 1_705_354_566
CENTER = datetime.fromtimestamp(MARKER, UTC)
FRONTEND = ServiceId(name="frontend")
INCIDENT_ID = "ob-017"


@pytest.fixture
def case_directory(tmp_path: Path) -> Path:
    path = tmp_path / "re2ob_checkoutservice_cpu_1"
    path.mkdir()
    (path / "inject_time.txt").write_text(f"{MARKER}\n")
    pq.write_table(
        pa.table(
            {
                "time": [MARKER + offset for offset in (-3, -2, -1, 0, 1, 2)],
                "frontend_cpu": [15.0, 0.0, None, float("nan"), 2.5, 18.0],
                "checkoutservice_mem": [25.0, 26.0, 27.0, 28.0, 29.0, 30.0],
                "ground_truth": [1, 1, 1, 1, 1, 1],
            }
        ),
        path / "metrics.parquet",
    )
    pq.write_table(
        pa.table(
            {
                "timestamp": [MARKER - 2, MARKER, MARKER, MARKER + 2],
                "container_name": [
                    "frontend",
                    "frontend",
                    "checkoutservice",
                    "frontend",
                ],
                "message": [
                    "cache miss",
                    "Cache Miss",
                    "cache miss",
                    "cache miss after cutoff",
                ],
            }
        ),
        path / "logs.parquet",
    )
    pq.write_table(
        pa.table(
            {
                "startTime": [MARKER * 1_000_000 + offset for offset in (-1, 1, 4, 6)],
                "duration": [9, 7, 6, 5],
                "serviceName": [
                    "frontendservice",
                    "frontendservice",
                    "checkoutservice",
                    "trace-only",
                ],
                "traceID": ["first", "first", "first", "second"],
                "spanID": ["root", "child", "checkout", "other"],
                "parentSpanID": [None, "root", "child", None],
                "operationName": ["root request", "GET /cart", "checkout", "operation"],
                "methodName": [None, "GET", None, None],
                "statusCode": [None, 200, None, None],
            }
        ),
        path / "traces.parquet",
    )
    return path


def test_metrics_are_unpivoted_and_windowed_without_filling_missing_values(
    case_directory: Path,
) -> None:
    case = load_re2_ob_case(case_directory, incident_id=INCIDENT_ID, window_seconds=2)
    wide_window = TimeWindow(
        start=CENTER - timedelta(seconds=6), end=CENTER + timedelta(seconds=6)
    )
    query = MetricQuery(window=wide_window, service=FRONTEND, name="cpu")

    result = case.reader.query_metrics(query)
    assert result.status is Availability.OK
    assert [(point.timestamp, point.value) for point in result.records] == [
        (CENTER - timedelta(seconds=2), 0.0),
        (CENTER + timedelta(seconds=1), 2.5),
    ]
    assert all(point.unit is None for point in result.records)
    limited = case.reader.query_metrics(
        MetricQuery(window=wide_window, service=FRONTEND, name="cpu", limit=1)
    )
    assert limited.records == result.records[:1]
    assert limited.truncated

    subsecond = TimeWindow(
        start=CENTER - timedelta(seconds=2) + timedelta(microseconds=1),
        end=CENTER + timedelta(seconds=1, microseconds=1),
    )
    assert [
        point.value
        for point in case.reader.query_metrics(
            MetricQuery(window=subsecond, service=FRONTEND)
        ).records
    ] == [2.5]


def test_log_and_trace_predicates_keep_service_identity_and_source_timing(
    case_directory: Path,
) -> None:
    case = load_re2_ob_case(case_directory, incident_id=INCIDENT_ID, window_seconds=2)
    window = TimeWindow(
        start=CENTER - timedelta(seconds=2), end=CENTER + timedelta(seconds=2)
    )
    logs = case.reader.search_logs(
        LogQuery(window=window, service=FRONTEND, contains="cache miss")
    )
    assert [(log.timestamp, log.body) for log in logs.records] == [
        (CENTER - timedelta(seconds=2), "cache miss")
    ]
    assert (
        case.reader.search_logs(
            LogQuery(
                window=window, service=ServiceId(name="frontend", namespace="other")
            )
        ).status
        is Availability.EMPTY
    )

    root, child = case.reader.get_traces(
        TraceQuery(window=window, service=FRONTEND, trace_id="first")
    ).records
    assert root.parent_span_id is None
    assert child.parent_span_id == root.span_id
    assert child.trace_id == root.trace_id == "first"
    assert child.service == FRONTEND
    assert child.start == CENTER + timedelta(microseconds=1)
    assert child.end - child.start == timedelta(microseconds=7)
    assert child.attributes == {
        "rcaeval.method_name": "GET",
        "rcaeval.status_code": 200,
    }

    subwindow = TimeWindow(start=CENTER, end=CENTER + timedelta(microseconds=4))
    spans = case.reader.get_traces(TraceQuery(window=subwindow, trace_id="first"))
    assert spans.records == (child,)
    assert case.reader.get_services().records == (
        ServiceId(name="checkoutservice"),
        FRONTEND,
        ServiceId(name="trace-only"),
    )


def test_null_log_message_preserves_record_and_search_semantics(
    case_directory: Path, tmp_path: Path
) -> None:
    path = case_directory / "logs.parquet"
    pq.write_table(
        pa.table(
            {
                "timestamp": [MARKER - 1, MARKER],
                "container_name": ["frontend", "frontend"],
                "message": [None, "cache miss"],
            }
        ),
        path,
    )
    reader = load_re2_ob_case(
        case_directory, incident_id=INCIDENT_ID, window_seconds=2
    ).reader
    bundle = export_re2_ob_bundle(
        case_directory, tmp_path / "opaque", incident_id=INCIDENT_ID, window_seconds=2
    )
    replay = ReplayReader.from_bundle(bundle)
    window = TimeWindow(
        start=CENTER - timedelta(seconds=2), end=CENTER + timedelta(seconds=2)
    )
    request = LogQuery(window=window, service=FRONTEND)
    raw, observed = reader.search_logs(request), replay.search_logs(request)
    first, second = raw.records
    assert observed.records == raw.records
    assert first.body == "" and first.attributes == {"rcaeval.message_missing": True}
    assert second.body == "cache miss" and not second.attributes
    search = LogQuery(window=window, service=FRONTEND, contains="cache miss")
    assert (
        reader.search_logs(search).records
        == replay.search_logs(search).records
        == (second,)
    )


def test_label_is_evaluator_only_and_missing_file_is_unavailable(
    case_directory: Path,
) -> None:
    (case_directory / "logs.parquet").unlink()
    case = load_re2_ob_case(case_directory, incident_id=INCIDENT_ID)
    label = read_re2_ob_ground_truth(case_directory, incident_id=INCIDENT_ID)
    window = TimeWindow(
        start=case.incident.observation_start, end=case.incident.observation_end
    )

    assert case.incident.available_signals == (Signal.METRICS, Signal.TRACES)
    assert (
        case.reader.search_logs(LogQuery(window=window)).status
        is Availability.UNAVAILABLE
    )
    assert (
        case.reader.get_traces(TraceQuery(window=window, trace_id="unknown")).status
        is Availability.EMPTY
    )
    assert str(case_directory) not in repr(case)
    visible = case.incident.model_dump(mode="json")
    assert set(visible) == {
        "incident_id",
        "source",
        "available_signals",
        "observation_start",
        "observation_end",
        "schema_version",
    }
    assert label.incident_id == visible["incident_id"]
    assert label.root_service == ServiceId(name="checkoutservice")
    assert (label.fault_type, label.repetition) == ("cpu", 1)
    assert case.incident.source == "rcaeval/re2-ob"
    with pytest.raises(ValueError, match="opaque"):
        load_re2_ob_case(case_directory, incident_id=case_directory.name)


def test_invalid_source_schema_is_rejected(case_directory: Path) -> None:
    pq.write_table(pa.table({"timestamp": [MARKER]}), case_directory / "logs.parquet")

    with pytest.raises(ValueError, match="invalid RE2-OB logs schema"):
        load_re2_ob_case(case_directory, incident_id=INCIDENT_ID)


def test_exported_re2_ob_matches_the_adapter_at_subsecond_boundaries(
    case_directory: Path, tmp_path: Path
) -> None:
    direct = load_re2_ob_case(case_directory, incident_id=INCIDENT_ID, window_seconds=2)
    path = export_re2_ob_bundle(
        case_directory, tmp_path / "bundle", incident_id=INCIDENT_ID, window_seconds=2
    )
    replay = ReplayReader.from_bundle(path)
    window = TimeWindow(start=CENTER, end=CENTER + timedelta(microseconds=4))
    span_query = TraceQuery(window=window, trace_id="first", service=FRONTEND, limit=1)
    assert replay.get_traces(span_query) == direct.reader.get_traces(span_query)
    assert (
        replay.get_traces(span_query).records[0].attributes["rcaeval.status_code"]
        == 200
    )
    logs = LogQuery(window=window, service=FRONTEND, contains="Cache")
    assert replay.search_logs(logs) == direct.reader.search_logs(logs)


@pytest.mark.parametrize(("suite", "fault"), [("re2", "delay"), ("re3", "f3")])
def test_sock_shop_bundle_matches_reader_without_an_injection_file(
    tmp_path: Path, suite: str, fault: str
) -> None:
    source = tmp_path / f"{suite}ss_carts_{fault}_2"
    load_case = load_re2_ss_case if suite == "re2" else load_re3_ss_case
    wrong_loader = load_re3_ss_case if suite == "re2" else load_re2_ss_case
    export_bundle = export_re2_ss_bundle if suite == "re2" else export_re3_ss_bundle
    read_label = (
        read_re2_ss_ground_truth if suite == "re2" else read_re3_ss_ground_truth
    )
    source.mkdir()
    pq.write_table(
        pa.table(
            {
                "time": [MARKER - 2, MARKER + 2, MARKER + 3],
                "front-end_error": [0.0, 0.25, 1.0],
                "carts_cpu": [1.0, None, 3.0],
            }
        ),
        source / "metrics.parquet",
    )
    pq.write_table(
        pa.table(
            {"timestamp": [MARKER], "container_name": ["carts"], "message": ["retry"]}
        ),
        source / "logs.parquet",
    )
    incident_id = "ss-017"
    direct = load_case(source, incident_id=incident_id)
    assert direct.incident.source == f"rcaeval/{suite}-ss"
    assert direct.incident.available_signals == (Signal.METRICS, Signal.LOGS)
    assert direct.incident.observation_start == CENTER - timedelta(seconds=2)
    assert direct.incident.observation_end == CENTER + timedelta(seconds=4)
    label = read_label(source, incident_id=incident_id)
    assert (label.root_service.name, label.fault_type, label.repetition) == (
        "carts",
        fault,
        2,
    )
    assert source.name not in direct.incident.model_dump_json()
    with pytest.raises(ValueError, match="opaque"):
        load_case(source, incident_id=source.name)
    with pytest.raises(ValueError, match="case directory"):
        wrong_loader(source, incident_id=incident_id)

    window = TimeWindow(start=CENTER, end=CENTER + timedelta(seconds=3))
    bounded = load_case(source, incident_id=incident_id, window=window)
    replay = ReplayReader.from_bundle(
        export_bundle(
            source, tmp_path / "bundle", incident_id=incident_id, window=window
        )
    )
    assert bounded.incident == replay.incident
    query = MetricQuery(
        window=window, service=ServiceId(name="front-end"), name="error"
    )
    assert [point.value for point in replay.query_metrics(query).records] == [0.25]
    assert replay.query_metrics(query) == bounded.reader.query_metrics(query)
    assert replay.search_logs(LogQuery(window=window)) == bounded.reader.search_logs(
        LogQuery(window=window)
    )
    assert (
        replay.get_traces(TraceQuery(window=window)).status is Availability.UNAVAILABLE
    )
    assert replay.get_traces(TraceQuery(window=window)) == bounded.reader.get_traces(
        TraceQuery(window=window)
    )


def test_sock_shop_default_window_requires_recorded_timestamps(tmp_path: Path) -> None:
    source = tmp_path / "re2ss_carts_delay_2"
    source.mkdir()
    with pytest.raises(ValueError, match="requires metrics"):
        load_re2_ss_case(source, incident_id="ss-017")
    pq.write_table(
        pa.table({"time": pa.array([], type=pa.int64())}), source / "metrics.parquet"
    )
    with pytest.raises(ValueError, match="no recorded observation bounds"):
        load_re2_ss_case(source, incident_id="ss-017")


def test_local_re2_ob_snapshot() -> None:
    archive = os.environ.get("SIOPS_RE2_OB_ROOT")
    if not archive:
        pytest.skip("set SIOPS_RE2_OB_ROOT to the local RE2-OB Parquet snapshot")
    directories = sorted(Path(archive).glob("re2ob_*"))
    assert len(directories) == 90
    for i, directory in enumerate(directories, 1):
        incident_id = f"ob-smoke-{i:03d}"
        case = load_re2_ob_case(directory, incident_id=incident_id)
        label = read_re2_ob_ground_truth(directory, incident_id=incident_id)
        window = TimeWindow(
            start=case.incident.observation_start, end=case.incident.observation_end
        )
        assert case.incident.available_signals == (
            Signal.METRICS,
            Signal.LOGS,
            Signal.TRACES,
        )
        assert label.incident_id == case.incident.incident_id
        assert directory.name not in case.incident.model_dump_json()

        metrics = case.reader.query_metrics(MetricQuery(window=window, limit=3))
        logs = case.reader.search_logs(LogQuery(window=window, limit=3))
        spans = case.reader.get_traces(
            TraceQuery(window=window, service=FRONTEND, limit=3)
        )
        services = case.reader.get_services()
        assert (
            metrics.status
            is logs.status
            is spans.status
            is services.status
            is Availability.OK
        )
        assert len(metrics.records) == len(logs.records) == len(spans.records) == 3
        assert metrics.truncated and logs.truncated and spans.truncated
        assert all(window.contains(point.timestamp) for point in metrics.records)
        assert all(window.contains(log.timestamp) for log in logs.records)
        assert all(
            window.contains(span.start) and span.service == FRONTEND
            for span in spans.records
        )
        assert FRONTEND in services.records
