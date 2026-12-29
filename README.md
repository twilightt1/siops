# SIOps

SIOps is a Python toolkit for root cause analysis of microservice incidents. It captures and replays metrics, logs and traces, ranks possible causes, and saves the evidence behind bounded investigations. It supports Python 3.11 and 3.12.

See the [evaluation guide](EVALUATION.md) for benchmark protocols and results.

## Install the alpha

From a Python 3.11 or 3.12 virtual environment, install the [v0.1.0a42 release wheel](https://github.com/twilightt1/siops/releases/tag/v0.1.0a42) with the telemetry tools. Run the demo in a working directory where SIOps can create its output folders.

```sh
python -m pip install 'siops[telemetry] @ https://github.com/twilightt1/siops/releases/download/v0.1.0a42/siops-0.1.0a42-py3-none-any.whl'
siops --version
siops demo ./siops-demo
```

The demo runs offline and uses synthetic probes and OTLP metrics, logs and traces. SIOps detects failing checkout requests, captures the incident window and ranks `inventory` first. Open `./siops-demo/report.html` in a browser to see the alert, evidence and trace topology.

In **Trace dependencies**, open a service or follow a neighbor link to see its observed callers and callees. Expand **All observed edges** for the complete table.

The demo also saves `./siops-demo/incident.zip` with the report, verified evidence and the replay bundle. Unpack it on the same or another machine with SIOps installed.

```sh
siops unpack ./siops-demo/incident.zip ./received
siops inspect ./received/alert-0001/bundle
siops verify ./received
siops replay ./received alert-0001 ./replayed
```

Use the generated `probes.jsonl` and `otlp/` directory to try the input side of the same workflow with `siops triage`. The demo requires no external telemetry, model or API key.

## Quick start from source

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run these commands from the repository root.

```sh
uv sync --locked --no-dev --extra telemetry --python 3.12
uv run --no-sync siops demo "$(mktemp -d)/siops-demo"
```

To display zsh completions explicitly, run `_SIOPS_COMPLETE=source_zsh siops`.

## Development checks

```sh
uv sync --locked --extra lab --extra agent --python 3.12
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy
uv run --no-sync pytest
uv audit --locked --python-version 3.12
uv build --python 3.12
```

GitHub Actions runs these checks on Python 3.11 and 3.12. The source distribution includes the SDK and CLI source, tests, synthetic examples, developer guide and lockfile.

The [dependency audit workflow](https://github.com/twilightt1/siops/actions/workflows/dependency-audit.yml) also checks the lockfile weekly on the default branch. Maintainers can run it manually from GitHub Actions.

The [public release smoke workflow](https://github.com/twilightt1/siops/actions/workflows/release-smoke.yml) checks the uploaded artifact hashes, rebuilds the wheel from the published source distribution, and compares package files, project metadata, and entry points. It also reruns the installed demo on Linux, macOS, and Windows with Python 3.11 and 3.12.

See [Contributing](CONTRIBUTING.md) to reproduce a problem or prepare a change. The [architecture guide](docs/architecture.md) follows an incident from alert to replay. The [developer guide](docs/developer-guide.md) covers telemetry readers, detectors, rankers, and query schedulers.

To share results from another installation or benchmark run, use the [reproduction report form](https://github.com/twilightt1/siops/issues/new?template=reproduction.yml).

## Read a local RCAEval case

With the `telemetry` extra installed, call `load_re2_ob_case(directory, incident_id=opaque_id)` from `siops.adapters.rcaeval` for an extracted RE2-OnlineBoutique Parquet case. Use its `incident` and `reader` to query the bounded observation window. The evaluator can call `read_re2_ob_ground_truth` separately with the same ID.

Set `SIOPS_RE2_OB_ROOT` to the local dataset root when running `pytest` to exercise all 90 cases in the snapshot.

Use `export_re2_ob_bundle(source, destination, incident_id=opaque_id)` to write a new bundle. Its manifest and Parquet files contain incident metadata, telemetry and service inventory. Keep the evaluator's label index in a separate directory.

For RE2-Sock Shop Parquet cases, use `load_re2_ss_case` or `export_re2_ss_bundle` with an opaque ID. These functions default to the recorded metric timestamps and accept an explicit `TimeWindow` for a bounded observation. The evaluator can call `read_re2_ss_ground_truth` separately.

For RE3-Sock Shop, the equivalent functions are `load_re3_ss_case`, `export_re3_ss_bundle`, and the evaluator's `read_re3_ss_ground_truth`. Bundles retain the `rcaeval/re3-ss` source identifier.

Open a bundle with `ReplayReader.from_bundle(destination)` from `siops.telemetry.replay`. Its queries use half-open UTC windows. An optional timezone-aware `as_of` bounds timestamped records by event time. To compare saved bundles with the source adapter, also set `SIOPS_RE2_OB_BUNDLES` to the bundle root and `SIOPS_RE2_OB_LABELS` to the evaluator's JSON index.

Use `reader.with_missing_telemetry(seed=4101, percent=30)` to open an independent replay variant over the same Parquet files. It samples `floor(percent × service–modality cells / 100)` without replacement. A masked service-specific query returns `unavailable`. Cross-service queries exclude masked rows before applying the limit, and service inventory stays visible. The evaluator can reproduce the mask with `siops.telemetry.missing.sample_missing_cells`.

Inspect one public bundle with the `telemetry` extra installed.

```sh
uv run --extra telemetry siops inspect ./incident-0042 --seed 4101
```

The JSON shows the observation window, service inventory, stored row counts and the seed mask totals. `--mask-percent` overrides the default of 30. Skip `--seed` for baseline metadata. Keep ground truth in the separate evaluator index.

Select `--mask-mode service-clustered` to concentrate the same number of
masked cells on whole services. If the cell count leaves a remainder, the
remaining one or two cells come from one other service. The inspector reports
the mask mode and the number of fully masked services. Pass
`--mask-seed 4101 --mask-mode service-clustered` to `siops agent`, or set
`"mask_mode": "service-clustered"` on a benchmark condition. In the Python SDK,
import `MaskMode` from `siops.telemetry.missing` and pass
`mode=MaskMode.SERVICE_CLUSTERED` to `with_missing_telemetry`.
The count covers planned service–modality cells, including cells whose source
data was already unavailable.

## Run offline RCA

```sh
uv run --extra telemetry siops investigate ./incident-0042 --detector robust --ranker graph
```

The command compares telemetry before and after the observation midpoint. Set `--incident-at` to use another timezone-aware event marker. Use the `lab` extra when selecting `--detector isolation-forest`. The default detector is `robust`, and the rankers are `anomaly`, `temporal` and `graph`. JSON output includes ranked services, metric shifts, trace edges and truncation indicators. No API key is required.

Run the deterministic investigation workflow with a query cap and an evidence directory.

```sh
uv run --extra telemetry siops agent ./incident-0042 --queries 5 --evidence-dir ./run/evidence
```

The default fixed policy uses a preset query order. `--policy adaptive` selects each subsequent query from the evidence received so far. Both use the same evidence scoring. `--mask-seed` applies the 30% replay mask. The report links the observed candidates to saved query responses by artifact ID and records abstention, tool calls and the stop reason.

If you know which services a failing request uses, repeat `--prioritize-service` in the desired order. Each value can be a unique service name or a JSON identity such as `'{"name":"checkout","namespace":"store","environment":"production"}'`. The agent uses these priorities when scheduling queries and scores candidates using the resulting evidence. The same query budget applies.

For an asymmetric observation window, pass the alert time to `siops agent --incident-at` as an ISO 8601 timestamp with an offset. The CLI uses the bundle midpoint by default. `--window-seconds` caps each side of the chosen timestamp at the available telemetry bounds. The JSON report records both time windows, and the query evidence records the bounded window each call used.

When a known healthy period ends before the incident, pass its end time with `--reference-end` to `siops agent` or `siops investigate`. Supply an ISO 8601 timestamp with an offset, after the bundle start and at or before the incident start. For `agent`, `--window-seconds` caps the reference window backward from this cutoff and the incident window forward from `--incident-at`. Each agent query spans both windows. Records in the gap count toward the query record limit. The ranker scores records inside the comparison windows.

`--explore-services 4` starts with one metrics query per distinct service in priority order, up to four services. The policy then picks the remaining queries. The initial count is capped by the query budget and inventory size. Set the same count for fixed and adaptive to give both the same initial query order. Both `triage` and `watch` accept this option.

`--policy coverage` uses an initial count of 80% of the query budget, rounded up, when you omit `--explore-services`. For local model reasoning, install the `agent` extra and run Ollama on `127.0.0.1` with a model already installed.

```sh
uv run --extra telemetry --extra agent siops agent ./incident-0042 --policy coverage \
  --reasoner hybrid --model qwen3.5:9b --evidence-dir ./run/evidence
```

The LangGraph workflow sends compact comparisons to the local model and checks every citation against stored observations. `--reasoner llm-only` uses the same observations with the detector's candidate ranking omitted. `--model-tokens` caps the model context and reported token usage. The workflow abstains when evidence or budget is insufficient.

If your logs use different markers, pass `--log-contains 'timeout'` to
`agent`, `triage`, or `watch`. The substring is literal and case-sensitive.
Use `--all-logs` to score increases in log volume without a body filter. Both
options keep the same query budget. Truncated log matches do not update the
score. The default substring is `error`.

## Benchmark replay

Use the wheel with the `telemetry` extra from the quickstart. A snapshot arm that selects `isolation-forest` requires the `lab` extra.

### Try the benchmark offline

Use the `received` directory from [the installed quickstart](#install-the-alpha). Convert its bundled synthetic incident into a benchmark and replay it with fixed and adaptive policies.

```sh
siops benchmark prepare-triage ./prepared ./received
siops benchmark predict ./prepared/benchmark.json ./prepared/bundles ./benchmark-run
siops benchmark verify ./benchmark-run
```

The demo generates an inventory fault. Save the following as `label_demo.py` in the same working directory to assign that known cause to the opaque case ID.

```python
import json
from pathlib import Path

evaluator = Path("prepared/evaluator")
mapping = json.loads((evaluator / "case-map.json").read_text(encoding="utf-8"))
case_id = mapping["cases"][0]["id"]
labels = {"cases": [{"id": case_id, "services": [{"name": "inventory"}]}]}
(evaluator / "demo-labels.json").write_text(json.dumps(labels), encoding="utf-8")
```

```sh
python label_demo.py
siops benchmark score ./benchmark-run/predictions.json ./prepared/evaluator/demo-labels.json > scores.json
siops benchmark report ./scores.json ./benchmark.html
```

Open `benchmark.html` to see both policies under full telemetry and the seeded 30% mask. The full-telemetry rows should rank `inventory` first. The predictor needs only `benchmark.json` and `bundles/`. Keep the evaluator directory with the scorer.

### Prepare RCAEval cases

To try the pipeline with two real cases, fetch a small subset of the pinned [RCAEval Parquet
source](https://huggingface.co/datasets/phamquiluan/RCAEval/tree/8b6c06a7a15bcecdbf70b611a13b789c5925dc17).

```sh
siops benchmark fetch-rcaeval ./rcaeval-parquet --dataset re2-ob --limit 2
siops benchmark prepare-rcaeval ./rcaeval-parquet ./prepared --dataset re2-ob --jobs 4
siops benchmark predict ./prepared/benchmark.json ./prepared/bundles ./benchmark-run
siops benchmark score ./benchmark-run/predictions.json ./prepared/evaluator/labels.json > scores.json
siops benchmark report ./scores.json ./benchmark.html
```

Omit `--limit` to fetch the whole cohort. The pinned RE2-OB inputs occupy
about 923 MB. The download verifies source sizes and upstream digests and
writes a receipt. Preparation verifies the received files again and keeps
the receipt with the evaluator inputs. Use `--revision` with a full dataset
commit SHA to choose another revision. If you have extracted case folders
locally, start at `prepare-rcaeval`.

Both commands accept `re2-ob`, `re2-ss`, and `re3-ss`. Preparation uses the
recorded injection time and exports 60 seconds on each side by default. Set `--window-seconds` to change this cap. Telemetry gaps already
present in the source remain part of the benchmark. The generated manifest
runs fixed and adaptive policies with full telemetry and one nominal 30%
mask. Edit the public manifest to change the arms or replay conditions.

Share `benchmark.json` and `bundles/` with the prediction runner. Keep
`evaluator/` and the raw RCAEval folders on the evaluator side. The private
`case-map.json` records the source case fingerprints and their opaque bundle
IDs. Pass `--case-map ./prepared/evaluator/case-map.json` to a fresh
preparation to reuse the same inputs and IDs.

### Benchmark alert captures

Use completed alerts from `siops watch`, `siops triage`, or an extracted
`siops export` archive as known-incident benchmark inputs.

```sh
siops benchmark prepare-triage ./prepared ./watch-run ./triage-run
siops benchmark predict ./prepared/benchmark.json ./prepared/bundles ./benchmark-run
```

Preparation copies the declared bundle files, preserves the alert timestamp
and observation window, and assigns stable case IDs from the telemetry
content and timestamps. It rejects duplicate captures. Pending or skipped
alerts appear in the evaluator's `case-map.json`. The manifest includes only
completed alerts. Create your evaluator's `labels.json` using
that map, then run `siops benchmark score`. The prepared inputs do not carry
the previous investigations, the evaluator labels, or the original run paths.
Keep `evaluator/` separate when sharing the manifest and bundles.

### Score alerts and RCA end to end

Use the saved `triage.json` from each run, including healthy controls and
runs with no alerts. Put the summaries at `RUN_ROOT/<id>/triage.json` and
supply evaluator labels separately.

```sh
siops benchmark score-triage ./runs ./evaluator/triage-labels.json > e2e-scores.json
```

For each run, label the time observed by each monitor and any ground-truth
incident intervals. This example has one monitor and one incident.

```json
{
  "runs": [{
    "id": "run-001",
    "exposure": [{
      "monitor": {"name": "request-probe"},
      "window": {"start": "2026-01-01T00:00:00Z", "end": "2026-01-01T00:10:00Z"}
    }],
    "incidents": [{
      "id": "episode-001",
      "monitor": {"name": "request-probe"},
      "window": {"start": "2026-01-01T00:02:00Z", "end": "2026-01-01T00:04:00Z"},
      "culprits": [{"name": "inventory", "namespace": "shop"}]
    }]
  }]
}
```

Use `"incidents": []` for a healthy control. Monitor and culprit identities
match the full recorded service identity, including namespace and environment
when present. Incident intervals are half-open and cannot overlap on a monitor.
The first alert for that monitor inside an interval counts as detected. Alerts
outside intervals and duplicate alerts count against detection precision and F1.
The false-alert rate per negative hour counts only alerts outside incident
intervals. The denominator is the total time monitored outside those intervals.
RCA Top-1 and MRR count missed alerts, unfinished investigations and abstentions
as misses. The report includes Top-1 conditional on detection and per-incident
results. Metrics with no denominator are `null`.

### Compare query budgets

Set `queries` on each replay condition to override the manifest default for
all agent arms in that condition. Keep the mask and seed fixed to compare
budgets on the same observations. For a masked budget sweep, use conditions
like these in your manifest.

```json
[
  {"name": "mask30-q0", "mask_percent": 30, "seeds": [4101], "queries": 0},
  {"name": "mask30-q3", "mask_percent": 30, "seeds": [4101], "queries": 3},
  {"name": "mask30-q5", "mask_percent": 30, "seeds": [4101], "queries": 5},
  {"name": "mask30-q10", "mask_percent": 30, "seeds": [4101], "queries": 10}
]
```

The score report includes the configured cap and actual query counts.
A zero-query agent uses no telemetry calls. Snapshot arms still read
the available snapshot and report their own query counts.

### Simulate delayed telemetry

Set a replay condition's `delay_seconds` to a mapping such as
`{"metrics": 15, "traces": 5}`. Each record is modeled as arriving that
many seconds after its stored event timestamp. For spans, replay uses the
stored start timestamp. Only arrivals strictly before the original incident
cutoff are visible. The reference and incident windows, event timestamps,
and service inventory retain their original values. When delays hide all
matching rows from an available source, the query returns `empty`. Missing
or masked sources still return `unavailable`.

Combine delays with masks, dropped modalities, and per-condition query
budgets. For a single incident, pass `--delay metrics=15 --delay traces=5`
to `siops agent` with the same replay window and mask. This is fixed-lag
simulation over stored event times. The bundles do not need arrival timestamps.

### Build a manifest from your bundles

Run `siops benchmark predict` with the `telemetry` extra and a label-free manifest. Store
each bundle under its opaque case ID. The following example uses the synthetic
quickstart bundle. Set `BUNDLE_ROOT` to a directory containing that bundle as
`quickstart-001/`, or generate it directly at that path.

```json
{
  "cases": [{"id": "quickstart-001"}],
  "conditions": [
    {"name": "full"},
    {"name": "mask30", "mask_percent": 30, "seeds": [4101, 4102]}
  ],
  "arms": [
    {"name": "fixed", "mode": "agent", "policy": "fixed", "explore_services": 4},
    {"name": "adaptive", "mode": "agent", "policy": "adaptive", "explore_services": 4},
    {"name": "graph", "mode": "snapshot", "detector": "robust", "ranker": "graph"}
  ],
  "window_seconds": 60,
  "queries": 5
}
```

Save the manifest as `benchmark.json`. Replay writes `predictions.json` and
the agent's query evidence to a new directory outside the bundle root.

```sh
siops benchmark predict benchmark.json "$BUNDLE_ROOT" ./benchmark-run
```

On the evaluator side, save service identities in a separate `labels.json`.
The synthetic bundle's expected answer is `{"cases":[{"id":"quickstart-001","services":[{"name":"inventory"}]}]}`.

```sh
siops benchmark score ./benchmark-run/predictions.json labels.json > scores.json
```

The scorer needs only SIOps and the two JSON files. It reports Top-1 and MRR
from raw rankings, coverage and operational Top-1 after abstention, selective
accuracy among answered rows, query
counts and statuses, records read, median replay time, and paired Top-1
transitions within each condition. `queries` and `timeout_seconds` apply to
agent arms. Snapshot arms read two metric windows per service and one trace
window through the offline RCA engine, with read limits. Use measured query
costs when comparing snapshot and agent arms.

To include a local Ollama baseline, install the `agent` extra alongside `lab`,
start Ollama on loopback, and add an agent arm with a reasoning configuration
using an installed model.

```json
{
  "name": "local-hybrid",
  "mode": "agent",
  "policy": "fixed",
  "reasoner": {
    "mode": "hybrid",
    "model": "qwen3.5:9b",
    "max_tokens": 4096,
    "output_tokens": 128
  }
}
```

Use `"llm-only"` for reasoning that receives observations without detector
candidates. Use `--ollama-port` when the local server uses a different port.
The ledger records the installed model's digest. During replay, SIOps rejects a
different digest for that arm. Each model arm can nominate one evidence-backed
service or abstain. The benchmark scores the nominated service and reports
the trusted conclusion, abstention outcome, and prompt and completion tokens.

See the [benchmark SDK notes](docs/developer-guide.md#benchmark-replay) for
manifest fields and artifact layout.

### Try a Python query scheduler

Run [the scheduler example](examples/custom_scheduler.py) from the checkout
with a prepared benchmark and the `telemetry` extra.

```sh
python examples/custom_scheduler.py ./prepared/benchmark.json ./prepared/bundles ./custom-run
siops benchmark score ./custom-run/predictions.json ./prepared/evaluator/labels.json
```

A scheduler chooses the next service and modality from the remaining query
cells. The manifest selects it by name and the Python caller registers the
implementation. SIOps runs the queries and scores their evidence.

A scheduler can inspect counts by reference and incident window, the
latest event timestamp, and truncation for previously queried cells.
Inspect these summaries when a successful response may contain only
reference-period telemetry. See the [SDK guide](docs/developer-guide.md#query-scheduling).

### Verify benchmark evidence

SIOps can check the agent query artifacts in a saved
prediction run before scoring it.

```sh
siops benchmark verify ./benchmark-run
```

The command validates the ledger, verifies each saved response hash and its
query metadata, and checks candidate citations against successful responses
for the same service. It prints JSON and returns a nonzero status when a check
fails. The input is the prediction directory. Snapshot arms are counted
separately because they do not persist agent query artifacts.

### View benchmark results offline

```sh
siops benchmark report ./scores.json ./benchmark.html
```

Open the generated file in a browser to compare quality and coverage by replay
condition. Expand the cost and paired change tables for query totals, local
model token counts, and outcomes. Score files from current versions also
record the applied replay settings and local model digests. The HTML command
reads only the aggregate scores and runs with the base wheel.

### Evaluate abstention

Use an unthresholded deterministic agent arm from your validation data to
inspect how score margin affects coverage and selective risk.

```sh
siops benchmark risk-coverage ./validation/predictions.json ./validation-labels.json \
  --arm fixed --condition full > risk-coverage.json
```

The margin is the leading candidate's score minus the runner-up's score. A
single candidate is compared with zero. The curve keeps equal margins
together and preserves existing abstentions. At zero coverage, selective risk
is undefined. The margin is in ranker score units.

Choose a threshold on validation and pass it with `--threshold` to evaluate
that operating point on a separate unthresholded ledger. Apply the same
threshold in a deterministic agent arm with `min_score_margin` or pass
`--min-score-margin` to `siops agent`, `siops triage` or `siops watch`.
The report keeps rankings, citations, and all query outcomes for audit.

### Report paired uncertainty

To measure paired Top-1 uncertainty, supply an evaluator-only JSON file that
assigns every opaque case ID to one incident group. Put repeats of the same
fault scenario in the same group and choose the group assignments before scoring.

```json
{"cases": [{"id": "case-001", "group": "scenario-a"},
           {"id": "case-002", "group": "scenario-a"},
           {"id": "case-003", "group": "scenario-b"}]}
```

```sh
siops benchmark score ./benchmark-run/predictions.json ./prepared/evaluator/labels.json \
  --groups ./prepared/evaluator/groups.json --bootstrap-seed 4101 \
  --bootstrap-resamples 10000 > scores.json
```

Each comparison reports a 95% percentile interval for the raw Top-1
difference, and the range of differences after dropping one group at a time.
The resampling keeps all mask seeds of an incident and its paired predictions
together. Interpret intervals from few groups as exploratory.

### Score with the official RCAEval evaluator

On the evaluator side, use [RCAEval's export
command](https://github.com/phamquiluan/RCAEval/blob/1.12.3/docs/AGENTS.md#1-export)
to create the official answers JSONL from the corresponding original CSV
dataset. Pass that file and the private map from `prepare-rcaeval` to SIOps.
The bridge matches the exact source service, fault and repetition.

```sh
siops benchmark export-rcaeval ./benchmark-run/predictions.json \
  ./prepared/evaluator/case-map.json ./agent_tasks/re2-ob.answers.jsonl \
  ./official-score --arm fixed --condition mask30 --seed 4101

rcaeval-agent evaluate \
  --answers ./official-score/answers.jsonl \
  --predictions ./official-score/predictions.jsonl \
  --json-out ./official-score/result.json
```

The export contains the matching answer records for that cohort and one
prediction line per case. Use the service scores from RCAEval, including
AC@1, AC@3, AC@5, and Avg@5. RCAEval applies its own service normalization,
including database-service folding. Operational export writes an empty
ranking on abstention. `--ranking raw` preserves the ledger's raw ranking.
Export a separate seed when the condition contains several masks. A
baseline evaluated against these answers still needs matching telemetry
windows and an explicitly reported query budget for a fair comparison.

## Run a live Cart demo

The [14-second walkthrough in Vietnamese](https://github.com/twilightt1/siops/releases/download/v0.1.0a40/siops-live-cart-demo-vi.mp4) shows the alert, the Cart evidence in the incident report, and a matching replay after the stack stops.

With Bash, Git and Docker Compose 2.24.4 or later, run this from the SIOps checkout.

```sh
uv sync --locked --no-dev --extra telemetry --python 3.12
demo_dir=$(mktemp -d)
git clone --depth 1 --branch 3.2.0 \
  https://github.com/open-telemetry/opentelemetry-demo.git "$demo_dir/upstream"
uv run --no-sync bash examples/otel-demo/live.sh \
  "$demo_dir/upstream" "$demo_dir/cart-demo"
```

The script creates an isolated Compose project with a loopback storefront and records one Cart incident. It watches the probe stream, exports the completed alert, then stops the stack before verifying and replaying the ZIP. Open `$demo_dir/cart-demo/received/report.html`. The ZIP contains the report, bundle, and evidence. The source telemetry and the demo's expected cause stay in the output directory outside the ZIP.

The [Live Cart demo workflow](.github/workflows/live-demo.yml) runs the same walkthrough on Ubuntu when the demo setup changes. It can also be dispatched manually.

## Capture OpenTelemetry

`siops capture` reads Collector OTLP JSON Lines exports over an explicit UTC observation window and writes a replayable Incident Bundle. See the [local OpenTelemetry Demo walkthrough](https://github.com/twilightt1/siops/blob/v0.1.0a8/examples/otel-demo/README.md) for a cart failure, its alert, and the separate evaluator record.

For probe-driven investigations, feed timestamped HTTP outcomes and local Collector exports to `siops triage`. Open the resulting alert summary, ranked candidates, query ledger and trace dependencies with `siops report`.

```sh
uv run --extra telemetry siops triage ./probes.jsonl ./otlp ./triage-run
uv run --extra telemetry siops report ./triage-run ./incident-report.html
uv run siops verify ./triage-run
```

Use `siops verify` to check a saved triage or watch directory in scripts. It checks the query artifact checksums, matches their metadata to the ledger, and validates candidate citations. It emits JSON and returns a nonzero exit code when evidence is missing, invalid or mismatched.


### Strip content during capture and investigation

Pass `--strip-content` to `siops capture`, `siops triage`, or `siops watch`
to strip log bodies, severity text, span names, and most telemetry attributes
before writing Parquet bundles or query evidence. The bundle manifest records
the content profile. Service identities, timestamps, trace links, trace
status, and numeric metrics remain available. Collector source files retain
their original records.

Triage and watch use all-log volume in this mode. Use `siops agent --all-logs`
or set `"log_contains": null` on a benchmark arm to replay that log query
behavior. Scoring cannot use metric attributes that were stripped before
capture. For a saved Parquet source use
`siops triage PROBES BUNDLE OUTPUT --bundle-input --strip-content`.

### Export and replay on another machine

```sh
uv run --extra telemetry siops export ./triage-run ./incident.zip
uv run siops unpack ./incident.zip ./received
uv run --extra telemetry siops report ./received ./received-report.html
uv run --extra telemetry siops inspect ./received/alert-0001/bundle
uv run --extra telemetry siops replay ./received alert-0001 ./replayed
```

Open `received-report.html` in a browser. This report is generated by the receiver's installed SIOps. The `replay` command reruns a saved alert with the recorded policy, windows, query budget, and service priorities. It returns `matched` when the query evidence, candidate ranking, and investigation outcome agree, ignoring elapsed seconds. It returns `different` with exit code 1 if the replay changes any of those results.

This command requires settings saved by SIOps v0.1.0a37 or later with a built-in deterministic policy. Use `siops agent` on the exported bundle to run a new investigation with older captures or outputs transformed by `export --strip-content`.

The archive includes normalized telemetry and query responses as recorded, which can contain sensitive data. `siops unpack` checks every file against the included `SHA256SUMS`, verifies evidence citations against the saved ledger, and creates the output directory after the checks pass. `siops verify` can recheck evidence in that directory later. Follow the [security policy](SECURITY.md) when handling shared archives or reporting a security problem.

`siops unpack` checks the total expanded file size before extracting. The
default limit is 1 GiB. For a trusted larger archive, set `--max-bytes` to a
byte budget that fits the available disk space.

Use `siops export ./triage-run ./shared.zip --strip-content` to remove
log bodies and severity text, replace span names, clear log query filters,
and drop telemetry attributes except normalized trace status. It keeps
numeric measurements, metric names, service identities, timestamps, and
trace/span identifiers. Review those retained fields before sharing.
The export rebuilds evidence checksums and citations for the stripped records.
The report keeps the original outcomes and labels the export. Use
`siops agent` on the stripped bundle to investigate the reduced inputs. The saved
source run stays intact.

Each line in the probe log carries a timezone-aware `observed_at`, a `service` identity object, and an HTTP `status` or `null` for transport failure. The default opens an alert after two consecutive 5xx or failed probes and closes it after two responses below 500. A gap longer than ten seconds resets a streak. The workflow uses 30 seconds of telemetry on either side of detection and five fixed queries. Run triage after the Collector has flushed the window.

Use `siops watch ./probes.jsonl ./otlp ./live-run` while a producer appends probe outcomes. It emits JSON Lines for alert opening, recovery and completed investigation. It updates `triage.json` as events occur, so `siops report` can read the result while the watcher is running. Investigation starts when the probe stream covers the post-alert window and the five-second Collector settling period has passed.

To supply probes without an external recorder, start the following in one terminal, then start `watch` once the probe log exists. Use a new output path for each recording.

```sh
siops probe http://127.0.0.1:8080/health ./probes.jsonl --service storefront
```

`probe` sends a GET every two seconds by default. It records HTTP status codes, including redirects without following them. Transport failures produce a null status. `--interval` controls the minimum time between request starts. `--timeout` sets the socket timeout. Use `--samples` to end after a fixed number of outcomes or press Ctrl+C to stop. Keep the probe running through the post-alert window so the watcher has enough history to investigate.

Both `triage` and `watch` accept repeatable `--prioritize-service` options. Each alert resolves the ordered names or JSON service identities against its captured inventory. Missing or ambiguous choices are skipped for that alert. Replay uses the resolved identities saved for each alert.

```sh
siops watch ./probes.jsonl ./otlp ./live-run \
  --prioritize-service checkout --prioritize-service inventory
```

For long-running OTLP file exports, enable size rotation on each [Collector file exporter](https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/v0.166.0/exporter/fileexporter/README.md#file-rotation). Use uncompressed JSON Lines with the active filenames `metrics.jsonl`, `logs.jsonl` and `traces.jsonl`. For example, set `rotation: {max_megabytes: 16, max_backups: 3}`. SIOps reads the retained timestamped segments and the active file before filtering by event time. Each signal supports up to eight files, each up to 64 MiB and each batch up to 8 MiB. Size retention to cover the full incident window and Collector settling period.

## Trace policies

`--policy trace-challenger` uses the final query for traces of the runner-up when two services have comparable raw metrics. Its trace score uses the change in error odds across distinct traces. `--preserve-metric-attributes` scores metric series with their attributes retained. The default remains the fixed schedule with metrics grouped by name and unit.

`--policy trace-fallback` can redirect the final query to traces for the single service whose metrics returned unavailable. It otherwise follows the challenger policy. These options are available in `agent`, `triage` and `watch`.

SIOps is available under the [Apache License, Version 2.0](LICENSE).
