# Extend SIOps

SIOps exposes Python protocols for telemetry readers, anomaly detectors, and rankers. Pass an implementation directly to the investigation engine. No plugin registration is required.

## Telemetry readers

Implement [TelemetryReader](../src/siops/telemetry/reader.py) with `get_services`, `query_metrics`, `search_logs`, and `get_traces`. Return normalized models from [siops.telemetry](../src/siops/telemetry/__init__.py).

- Use timezone-aware UTC timestamps and half-open windows. Traces are selected by span start.
- Match the full service identity when a service is specified. Apply filters before the record limit.
- Return `ok` with records, `empty` for no matches, or `unavailable` when the signal could not be read.
- Use a stable output order. Mark the result as truncated if it contains only a prefix of matching records.
- Keep incident labels in an evaluator directory outside reader input.

[ReplayReader](../src/siops/telemetry/replay.py) and [OTLPFileReader](../src/siops/adapters/otlp.py) show implementations for Parquet and OpenTelemetry Collector files. The [reader contract tests](../tests/contract/test_telemetry_reader.py) cover boundaries, service identity and availability.

## Detectors and rankers

A [Detector](../src/siops/rca/detectors.py) scores a service's before/after metric samples. It returns `None` if it lacks comparable samples. A [Ranker](../src/siops/rca/rankers.py) scores the observed services using anomaly scores, optional onset timestamps, and dependencies derived from trace parent links. Both receive normalized telemetry or summaries and can run offline.

```python
from siops.rca import RCAEngine
from siops.telemetry import TimeWindow

engine = RCAEngine(detector=custom_detector, ranker=custom_ranker)
result = engine.investigate(
    reader,
    reference=TimeWindow(start=baseline_start, end=alert_at),
    incident=TimeWindow(start=alert_at, end=observation_end),
)
```

The [runnable ranker example](../examples/custom_ranker.py) uses trace dependencies to adjust scores for observed services. It works with the synthetic quickstart bundle. The example uses the bundle midpoint as the split between reference and incident windows.

```sh
sample_dir=$(mktemp -d)
uv run --locked --extra lab python examples/make_sample_bundle.py "$sample_dir/sample"
uv run --locked --extra lab python examples/custom_ranker.py "$sample_dir/sample"
```

The sample returns `ranked` with `inventory` first and names `downstream-example` as the ranker.

Run the [local checks](../README.md#development-checks) after making a change. For benchmarks, write predictions before loading labels and keep raw telemetry, model output, and evidence artifacts outside version control.
