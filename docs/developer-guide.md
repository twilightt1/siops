# Extend SIOps

SIOps exposes Python protocols for telemetry readers, anomaly detectors, and rankers. Pass an implementation directly to the investigation engine. No plugin registration is required.

See [SIOps architecture](architecture.md) for the alert-to-replay flow and the files each stage writes.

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
uv run --locked --extra telemetry python examples/make_sample_bundle.py "$sample_dir/sample"
uv run --locked --extra telemetry python examples/custom_ranker.py "$sample_dir/sample"
```

The sample returns `ranked` with `inventory` first and names `downstream-example` as the ranker.

Run the [local checks](../README.md#development-checks) after making a change. For benchmarks, write predictions before loading labels and keep raw telemetry, model output, and evidence artifacts outside version control.


## Query scheduling

Implement `QueryScheduler` from `siops.agent.scheduling` to select a
`QueryCell` for an `Investigator` or a benchmark arm. The investigator calls
it after the configured initial exploration. The scheduling context carries
the opaque incident ID, remaining cells, completed tool calls, observed
service scores, and remaining query count. A listed cell can still return
unavailable. Returning `None` defers to the built-in policy for that step.

Pass a named scheduler to `Investigator(scheduler=...)`. For benchmark replay,
set the arm's `scheduler` name and register a factory with
`predict_benchmark(..., schedulers={name: factory})`. Each case, arm, condition,
and seed gets a fresh scheduler instance. Unregistered names and choices
outside the remaining plan fail the replay. The manifest names a Python
implementation supplied by the caller. To use a custom scheduler, run the
Python SDK or the [scheduler example](../examples/custom_scheduler.py).

A scheduler receives read-only `context.observations`, indexed by
`QueryCell`. Each completed tool response contributes its returned row
count, counts in the reference and incident windows, latest event timestamp
(span start for traces), and truncation flag. The windows are available as
`context.reference` and `context.incident`. Failed or late calls appear in
`context.calls` without an observation summary. An unavailable response
has zero rows and keeps its status in `context.calls`. Use the truncation
flag when interpreting counts or the latest timestamp. The summary only
uses the rows already returned within the current query budget.

## Benchmark replay

Use `fetch_rcaeval_source` from `siops.benchmark_rcaeval_source` to fetch a
supported cohort from a pinned Hugging Face commit without the telemetry extra.
It stages the required files, verifies upstream Git object IDs or LFS
SHA-256 digests, and records per-file SHA-256 values in `rcaeval-source.json`.
Keep the fetched source directory on the evaluator side. Preparation checks
the receipt when present and preserves it under `evaluator/`.

Use `prepare_rcaeval_benchmark` and `RCAEvalDataset` from
`siops.benchmark_prepare` with the telemetry extra to create a benchmark from
extracted RCAEval Parquet cases. The SDK writes a new directory with the
public manifest and normalized bundles alongside an evaluator directory.
Use `RCAEvalCaseMap.model_validate_json` to reopen the evaluator's case
mapping for another preparation. The mapping preserves each opaque ID,
which is part of deterministic mask sampling. Preparation verifies the
source telemetry and injection file fingerprints against the mapping.
Pass a case map limited to the desired source folders to replay a specific
cohort. The public manifest exposes the known timestamp and the opaque ID.

Use `TriageLabels` and `score_triage_runs` from
`siops.benchmark_detection` to score detection and RCA from saved
`TriageRun` summaries. Keys in the run mapping match the evaluator's IDs.
Declare one continuous exposure per monitor, with start and end timestamps
for the observed stream. An alert at the final probe timestamp is included
in the exposed stream. Use separate runs for independently observed
episodes. Scoring reads the summaries and labels, and does not require
the bundle or evidence files.

Use `prepare_triage_benchmark` from `siops.benchmark_triage` to prepare
existing alert bundles. It returns a manifest for known-incident replay and
records the one-based source run index and original alert ID for each case
in the evaluator's map. Case IDs are stable across changes in input paths
and order. Preparation reads the saved triage summary and copies the declared
bundle files. It does not rerun alert detection or use the original rankings
to choose a new query.

Use `BenchmarkManifest` from `siops.benchmark` and `predict_benchmark` from
`siops.benchmark_replay` to replay Incident Bundles with installed telemetry
dependencies. Use `PredictionLedger`, `BenchmarkLabels`, and
`score_benchmark` from `siops.benchmark` to evaluate saved predictions.

A manifest declares cases, conditions and arms. Case IDs, condition names and
arm names use lowercase ASCII letters, digits, periods, underscores or hyphens
and begin with a letter or digit. Each case ID matches its bundle directory and
its Incident Bundle manifest ID. Use optional timezone-aware `incident_at` and
`reference_end` per case to override the default midpoint. The global
`window_seconds` caps the reference and incident windows at the available
bounds. Replay uses the bundle's event timestamps, including span start for
traces.

Each condition can combine `mask_percent` and `seeds` with a `drop` list of
whole signals such as `["logs", "traces"]`. Set `mask_mode` to
`"service-clustered"` to concentrate the same number of masked cells on whole
services, with any partial remainder on one other service. The default
`"cells"` preserves the existing service–modality mask. Both samplers use
only the public incident ID, service inventory and seed. Each arm sees the
same mask for a given case, condition and seed. Conditions can also override the global
`queries` budget for agent arms, including a budget of zero. Use identical
mask settings, seeds and windows across conditions to evaluate a budget sweep.
Snapshot arms read the available snapshot under every condition.
Agent arms accept an ordered `priorities` list
of unambiguous service names or full service identities, plus the deterministic
`policy` and optional `preserve_metric_attributes`. Set `explore_services` to
give two agent arms the same initial sequence of distinct service metrics
queries when they also share priorities. Any failed, empty, or unavailable
call counts toward the sequence and budget. The report stores the planned
count after applying the budget and inventory caps. Inspect `calls` for the
actual sequence if the deadline expired. Set an agent arm's `log_contains`
to a case-sensitive literal substring, or to `null` for unfiltered log
volume. Both deterministic and model-backed arms share the same filter.
The investigation records the configured value and the evidence artifact
records the actual log query. Snapshot arms support
`robust` and `isolation-forest` detectors and the `anomaly`, `temporal`, and
`graph` rankers.

For a local-model agent arm, set `reasoner.mode` to `llm-only` or `hybrid`
and `reasoner.model` to an installed Ollama tag. Use manifest schema version
`0.2` or omit the version for the current defaults. Optional fields include
`max_tokens` for the context budget, `output_tokens` for the completion cap,
and `expected_digest` to pin the model to a known 64-character digest before
replay. Pass `ollama_port` to the SDK or `--ollama-port` to the CLI to change
the loopback port. Model discovery uses the local server and does not pull
models. The arm's query cap and wall-time limit cover evidence collection
and the model verdict.

A deterministic arm is scored from its ranked candidates and its abstention
state. A model arm is scored from its evidence-checked conclusion. Since
the model returns one service, its reciprocal rank is one for a correct
nomination and zero otherwise. Its detector report remains in the ledger
to audit observations. The summary includes outcome counts and the observed
prompt and completion tokens. Calls with no usable token accounting have
zero observed tokens. Version 0.2 ledgers record the model identities per arm.
The scorer also reads version 0.1 ledgers without a model dependency.

The ledger embeds the effective manifest, SIOps version, SHA-256 fingerprints
for the bundle inputs, and a report for every case, condition, seed and arm.
The raw query response for an agent call is under
`evidence/<case>/<condition>/<seed>/<arm>/<artifact_id>.json`.
Read cost excludes the shared inventory and records telemetry read even if
the agent's deadline elapses before using the result. Include the environment
and dependencies separately when comparing replay time.

Use `render_benchmark_report` from `siops.benchmark_report` to render a
`BenchmarkEvaluation` as a standalone HTML file. New evaluations record
run settings and local model identities in `run`. Reports also accept older
score files without that metadata. They show aggregate metrics and counts
without loading the prediction ledger, telemetry, or evaluator labels.

The scorer requires one label entry per case. `services` lists accepted full
service identities, including namespace and environment where present.
Reciprocal rank uses the highest-ranked accepted identity and assigns zero
when no accepted identity is ranked. Pair counts use matching case and seed
within each condition. A case can appear in both transition lists if different
seeds produce different outcomes.

`selective_accuracy` is the share of answered rows with the correct service
ranked first. It is `null` at zero coverage. Selective risk is one minus
selective accuracy wherever accuracy is defined.

Use `risk_coverage` from `siops.benchmark_selective` or its CLI command on
an unthresholded deterministic agent arm to evaluate score margins. By
default it scores the operating point at zero and each distinct observed
margin. For a separate evaluation set, pass the frozen validation threshold
as `thresholds`. Answered rows stay eligible when their margin is greater
than or equal to the threshold. Native abstentions stay abstained. Query
cost covers the full replay, including any rejected rows. The report gives
total cases and incident–seed rows separately.

Set `min_score_margin` on `Investigator` or a deterministic `AgentArm` to
apply the threshold after scoring. A positive threshold rejects low-margin
nominations while preserving their raw rank and tool evidence. Model arms
use their evidence-verified verdicts for abstention.

Load `BenchmarkGroups` on the evaluator side and pass it as `groups` to
`score_benchmark` for a paired raw Top-1 interval. The file needs one entry
for every ledger case and at least two groups. Each bootstrap draw resamples
whole groups with replacement, preserving the paired differences, group sizes,
and seeds. Within a condition every incident has the same number of seeds, so
the estimate weights incidents equally. The output records the resampling
seed and count, the number of incidents and groups, and the minimum and
maximum effect after omitting one group. The results omit group names.

Use `export_rcaeval_predictions` from `siops.benchmark_rcaeval` to hand one
arm, replay condition, and seed to the official RCAEval scorer. It matches
the ledger's opaque IDs through `RCAEvalCaseMap` to the source cases from
the upstream answers file, checks service and fault labels, and retains
the official case IDs and answer fields. The service ranks use unqualified
names. `predictions.jsonl` carries observed query and token costs when present.
`export.json` records the selection and the number of nonempty rankings.
Keep the matched `answers.jsonl` on the evaluator side.


## Delayed replay

Use `reader.with_delayed_telemetry({Signal.METRICS: 15})` or a manifest
condition's `delay_seconds` mapping to simulate fixed per-modality delay.
The variant replaces its delay mapping and preserves other replay controls.
The cutoff is the explicit `as_of` clock, or the observation end when none
is given. An explicit clock later than the observation end gives pending
records time to become visible while still bounding event timestamps to
the saved window. The benchmark uses the original incident window end as
its clock and records the delay mapping in its ledger and HTML report.

## Content-stripped triage exports

Pass `strip_content=True` to `export_triage_run` in `siops.export` to
create a new replayable ZIP using the standard bundle schema. The export
writes `content-stripped.json` and a new checksum manifest. It keeps the
historical query statuses and ranking, while rewriting each response and
its references. Log responses retain the originally selected rows with
blank bodies, and the query filter is removed from the artifact. Verify
checks the integrity and metadata of the exported evidence. A new replay
can legitimately return different observations or ranks.


Use `OTLPFileReader(..., strip_content=True)` to apply the same content
projection before exposing records to the investigator. `TriageSession` and
`triage_probes` accept `strip_content=True` for live or recorded bundle
sources. When supplying a custom investigator, set `log_contains=None`.
The bundle manifest carries `content_profile="strip-content"` through
windowing, export and benchmark preparation.
