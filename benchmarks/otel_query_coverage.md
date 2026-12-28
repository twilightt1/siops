# Spending the fifth query on metrics or traces

The four-service [OpenTelemetry comparison](otel_trace_fallback.md) covered the entire metric inventory in four calls. The expanded fixture tests the same policies when the last call can instead acquire metrics from a service that has not been queried.

## Locked protocol

- Use two new local sessions of OpenTelemetry Demo 3.2.0 with the same seven-episode crossover per session. The eight sustained Cart and Product Catalog injections form the RCA evaluation set. Sham and transient controls are included for detector assessment. Currency and Recommendation run on both stacks. Real storefront requests drive those two paths, and their outcomes are recorded separately from the two detection probe streams.
- Use two consecutive failed probes to detect, 30-second pre- and post-detection windows, raw metric grouping and a budget of five calls. The first four metric calls must match across methods. Fixed uses the fifth call on the next service's metrics. Trace-challenger and trace-fallback use the same rules and trace scorer as the four-service benchmark, including the default to the next metric query when no trace follow-up is selected.
- The native order is Cart, Currency, Flagd, Frontend, Product Catalog and Recommendation. Score the native order as the primary comparison. Also run all six cyclic rotations, with no change to masks, telemetry or detector. Each service appears once in each position for a given incident and mask. This sensitivity analysis exposes the cost of taking the fifth slot away from a previously unqueried service. The primary order and rotations do not use the culprit label.
- Score full telemetry and masks 4101–4105 separately. The same mask applies across all methods and rotations within an incident. A nominal 30% mask hides five of eighteen cells, or 27.8%. After persisting predictions, join with evaluator-only labels. Count abstentions and missed detections as incorrect. Report Top-1, MRR, paired rescues and harms, ranks emitted and whether a culprit query received an `ok` response. Report the rotations by the culprit's metric position as well as in aggregate. The native results come from eight incident episodes. Neither repeated masks nor rotations add independent incidents.

## Native order

The two-failure detector matched all eight sustained incidents and alerted on four transient controls. Its median detection delay was 1.38 s. The three-failure threshold also matched all eight sustained incidents, with zero false alerts and a median delay of 2.00 s. The RCA comparison uses the locked two-failure threshold.

| Policy | Full Top-1 | Full MRR | Masked Top-1 | Masked MRR | Masked culprit queried / ok | Masked rescues / harms vs fixed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Fixed | 8/8 | 1.0000 | 28/40 | 0.7000 | 40 / 28 | 0 / 0 |
| Trace-challenger | 8/8 | 1.0000 | 28/40 | 0.7000 | 40 / 28 | 0 / 0 |
| Trace-fallback | 8/8 | 1.0000 | 22/40 | 0.5500 | 30 / 22 | 2 / 8 |

Trace-challenger used the fifth call for Product Catalog metrics in every native replay. Trace-fallback redirected 16 of 40 masked fifth calls to traces. It rescued two Cart rankings at its first metric position and harmed eight Product Catalog rankings at its fifth. In all eight harms, fixed read the culprit's metrics successfully. Seven replacement trace calls returned usable telemetry from another service. One was unavailable. Leaving out any one incident still leaves fallback two to seven correct rankings behind fixed across the remaining 35 masked rows.

## Rotating the service order

| Culprit metric position | Fixed full Top-1 | Challenger full Top-1 | Fallback full Top-1 | Fixed masked Top-1 | Challenger masked Top-1 | Fallback masked Top-1 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| First four | 32/32 | 32/32 | 32/32 | 112/160 | 112/160 | 131/160 |
| Fifth | 8/8 | 4/8 | 4/8 | 28/40 | 21/40 | 10/40 |
| Sixth | 0/8 | 0/8 | 0/8 | 0/40 | 0/40 | 0/40 |
| All rotations | 40/48 | 36/48 | 36/48 | 140/240 | 133/240 | 141/240 |

MRR equals each Top-1 rate in this study because every ranked culprit was first. With full telemetry, the rotating trace policies each lost four correct rankings versus fixed. Under masks, trace-challenger rescued zero and harmed seven. Trace-fallback rescued 19 and harmed 18. All 19 rescues had unavailable culprit metrics among the first four calls and positive trace evidence on the fifth. All 18 harms gave up the first metric query to the culprit. The three policies emitted 234, 234 and 231 rankings on the 240 masked rows, respectively. Each ran exactly five queries per detected incident. Repeated reads of the same service and signal produced matching statuses and evidence IDs across policies and rotations.

The native and rotated results measure order sensitivity on the same six-service cohort. They support keeping the fixed schedule as the default. The full and masked rows come from the same eight episodes. The expanded workload also changes the traffic mix, so a direct comparison with the earlier four-service cohort cannot isolate the effect of inventory size.

[Per-replay ranking and acquisition results](https://github.com/twilightt1/siops/releases/download/v0.1.0a6/otel-query-coverage-results.json) · [Detection scorecard](https://github.com/twilightt1/siops/releases/download/v0.1.0a6/otel-expanded-detection-results.json)

## Replay from the probe stream

Alpha 8 publishes the observed HTTP probe completions and one telemetry timeline per episode. The 14 episode bundles cover the original two-stack crossover. The inputs contain status codes and timestamps, normalized metrics, and spans with remapped IDs and error indicators. The predictor derives all alerts and observation windows from the probes. It keeps spans that finish by the end of each window.

From a checkout of tag `v0.1.0a8`, install the dependencies and run both prediction stages.

```sh
uv sync --locked --extra lab --python 3.12
replay_dir=$(mktemp -d)
release_url=https://github.com/twilightt1/siops/releases/download/v0.1.0a8
curl -fsSL "$release_url/SHA256SUMS" -o "$replay_dir/SHA256SUMS"
fetch_asset() {
  curl -fsSL "$release_url/$1" -o "$replay_dir/$1" &&
    (cd "$replay_dir" && awk -v name="$1" '$2 == name' SHA256SUMS | shasum -a 256 -c)
}
fetch_asset otel-probe-replay-inputs.tar.gz &&
  tar -xzf "$replay_dir/otel-probe-replay-inputs.tar.gz" -C "$replay_dir" &&
  uv run --locked --extra lab python benchmarks/otel_demo_e2e.py predict \
    --profile crossover --bundle-input --source "$replay_dir/inputs" \
    --output "$replay_dir/triage" &&
  uv run --locked --extra lab python benchmarks/otel_rca_factorial.py inventory-predict \
    --source "$replay_dir/triage" --output "$replay_dir/predictions"
```

Download the evaluator archive and reference outputs after predictions are written. Both scorecards use the frozen alpha 6 cohort.

```sh
fetch_asset otel-query-coverage-labels.tar.gz &&
  fetch_asset otel-expanded-detection-results.json &&
  fetch_asset otel-query-coverage-results.json &&
  tar -xzf "$replay_dir/otel-query-coverage-labels.tar.gz" -C "$replay_dir" &&
  uv run --locked --extra lab python benchmarks/otel_demo_e2e.py score \
    --profile crossover --predictions "$replay_dir/triage" --evaluator "$replay_dir/labels" \
    --output "$replay_dir/replayed-detection.json" &&
  uv run --locked --extra lab python benchmarks/otel_rca_factorial.py inventory-score \
    --predictions "$replay_dir/predictions" --evaluator "$replay_dir/labels" \
    --output "$replay_dir/replayed-inventory.json" &&
  cmp "$replay_dir/replayed-detection.json" "$replay_dir/otel-expanded-detection-results.json" &&
  cmp "$replay_dir/replayed-inventory.json" "$replay_dir/otel-query-coverage-results.json"
```

When working on a single episode, use `siops triage PROBES.jsonl TELEMETRY_BUNDLE OUTPUT --bundle-input`. This command uses the same detector and investigation pipeline as the batch benchmark.

The [OpenTelemetry replay workflow](../.github/workflows/replay.yml) checks both frozen scorecards when Python code or locked dependencies change. It verifies the release asset digests and writes all predictions before downloading the labels.

## Replay the released data

Alpha 7 provides separate prediction inputs and evaluator labels for the alpha 6 RCA result. The inputs contain 14 episode records and 12 investigated alert bundles at the two-failure threshold. The eight sustained episodes are the RCA scoring set.

The export keeps the service inventory, metric samples, trace error indicators and timestamps. It removes metric attributes, logs and prior investigation reports. It discards span names and other span attributes and remaps correlation IDs within each bundle. The masks still use the six-service, three-modality universe. The inventory comparison queries metrics and traces. Scores can match the earlier experiment byte for byte while evidence IDs reflect the released telemetry fields.

From a checkout of tag `v0.1.0a7`, install the locked Python dependencies and download the prediction archive. Verify each release file before using it.

```sh
uv sync --locked --extra lab --python 3.12
replay_dir=$(mktemp -d)
release_url=https://github.com/twilightt1/siops/releases/download/v0.1.0a7
curl -fsSL "$release_url/SHA256SUMS" -o "$replay_dir/SHA256SUMS"
fetch_asset() {
  curl -fsSL "$release_url/$1" -o "$replay_dir/$1" &&
    (cd "$replay_dir" && awk -v name="$1" '$2 == name' SHA256SUMS | shasum -a 256 -c)
}
fetch_asset otel-query-coverage-inputs.tar.gz
tar -xzf "$replay_dir/otel-query-coverage-inputs.tar.gz" -C "$replay_dir"
uv run --locked --extra lab python benchmarks/otel_rca_factorial.py inventory-predict \
  --source "$replay_dir/inputs" --output "$replay_dir/predictions"
```

Download the evaluator archive after predictions are written.

```sh
fetch_asset otel-query-coverage-labels.tar.gz
fetch_asset otel-query-coverage-results.json
tar -xzf "$replay_dir/otel-query-coverage-labels.tar.gz" -C "$replay_dir"
uv run --locked --extra lab python benchmarks/otel_rca_factorial.py inventory-score \
  --predictions "$replay_dir/predictions" --evaluator "$replay_dir/labels" \
  --output "$replay_dir/replayed.json"
cmp "$replay_dir/replayed.json" "$replay_dir/otel-query-coverage-results.json"
```

The archive starts from recorded alert windows. It reproduces the RCA comparison. The live workflow below collects probe outcomes and allows detector threshold evaluation.

## Collect a fresh cohort

```sh
bash examples/otel-demo/validate.sh "$DEMO_CHECKOUT" "$NEW_OUTPUT" expanded
uv run --locked --extra lab python benchmarks/otel_rca_factorial.py inventory-study \
  --source "$NEW_OUTPUT/predictions" --evaluator "$NEW_OUTPUT" \
  --output "$NEW_OUTPUT/inventory"
```

The runner writes all prediction ledgers before reading the evaluator labels. It scores each rotation separately and writes the pooled sensitivity table in `inventory/results.json`. Rotation 0 uses the native service order.

Each session produced about 59 MiB of trace data in the measured run. The local reader accepts up to 64 MiB per uncompressed signal file.

To export the same public fields from a fresh run of this isolated demo, use `benchmarks/export_otel_inventory_replay.py --capture "$NEW_OUTPUT" --evaluator "$NEW_OUTPUT" --output "$NEW_OUTPUT/replay"`. Use `--predictions "$NEW_OUTPUT/predictions"` in place of `--capture "$NEW_OUTPUT"` for the smaller alert-window export. Review the exported data before distributing it.
