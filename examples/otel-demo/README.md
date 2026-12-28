# Capture a cart incident from the local OpenTelemetry Demo

This example runs the frontend, cart, Valkey, flag service and Collector from OpenTelemetry Demo 3.2.0. The Collector retains metrics, logs and traces as OTLP JSON Lines. The storefront and cart export metrics every five seconds to give the ranker several samples on each side of the alert. Compose publishes only the storefront, on loopback. The demo uses a fresh local flag configuration and does not require a model or an API key. Docker Compose 2.24.4 or later is required for the overlay directives.

From the SIOps checkout, run the following in one shell.

```sh
uv sync --locked --extra lab --python 3.12
siops_repo="$PWD"
siops_run=$(mktemp -d)
git clone --depth 1 --branch 3.2.0 \
  https://github.com/open-telemetry/opentelemetry-demo.git "$siops_run/upstream"
mkdir "$siops_run/otlp" "$siops_run/flags"
cp "$siops_run/upstream/src/flagd/demo.flagd.json" "$siops_run/flags/"
export DEMO_VERSION=3.2.0
export SIOPS_OTLP_DIR="$siops_run/otlp" SIOPS_FLAG_DIR="$siops_run/flags"
export SIOPS_COLLECTOR_CONFIG="$siops_repo/examples/otel-demo/collector.yaml"
export SIOPS_UID="$(id -u)" SIOPS_GID="$(id -g)" SIOPS_DEMO_PORT=0

siops_compose() {
  docker compose -p siops-otel-demo --env-file "$siops_run/upstream/.env" \
    -f "$siops_run/upstream/compose.yaml" \
    -f "$siops_repo/examples/otel-demo/compose.siops.yaml" "$@"
}

siops_compose up -d --no-build --wait frontend
siops_frontend=$(siops_compose port frontend 8080)
uv run --no-sync python examples/otel-demo/run_cart_incident.py \
  --port "${siops_frontend##*:}" --flags "$SIOPS_FLAG_DIR" --output "$siops_run/incident"
```

The workload sends successful requests to the local fixture before enabling the built-in cart failure flag. The first observed HTTP 5xx defines the alert timestamp. The script restores the flag and writes public timestamps to `alert.json`. Evaluator-only fields and probe statuses are stored under `incident/evaluator/`. A missing 5xx fails the scenario.

Allow the Collector to flush its files, then capture and investigate the alert window.

```sh
sleep 5
siops_alert="$siops_run/incident/alert.json"
uv run --no-sync siops capture "$SIOPS_OTLP_DIR" "$siops_run/bundle" \
  --incident-id live-001 \
  --start "$(jq -r '.start' "$siops_alert")" \
  --end "$(jq -r '.end' "$siops_alert")"
uv run --no-sync siops inspect "$siops_run/bundle"
uv run --no-sync siops investigate "$siops_run/bundle" --ranker graph
uv run --no-sync siops agent "$siops_run/bundle" \
  --evidence-dir "$siops_run/evidence" > "$siops_run/prediction.json"
siops_compose down
```

The bundle is independent of the demo stack. Repeat `siops inspect` or `siops agent` on the same path after shutdown. Inspect the evaluator record separately when scoring the saved prediction.

For other local Collector instances, export uncompressed OTLP JSON Lines into `metrics.jsonl`, `logs.jsonl`, and `traces.jsonl`. Capture accepts absent signals and uses `service.name` for identity, with namespace and environment when supplied. Numeric gauge and sum points use the original values. Histogram means are exposed as separate `.mean` metrics when both sum and count are defined. The reader includes records whose event timestamps fall inside the half-open UTC window and ignores unfinished trailing batches. If the Collector rotates its exports, SIOps reads its timestamped JSONL segments before the active file. Each signal supports up to eight files, each up to 64 MiB and each batch up to 8 MiB.

The source and bundle contain telemetry from local demo requests. Review telemetry and evidence before sharing either directory. For reference, see [OpenTelemetry Demo feature flags](https://opentelemetry.io/docs/demo/feature-flags/) and the [Collector file exporter](https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/main/exporter/fileexporter/README.md).

## Reproduce probe-driven detection and investigation

The validation runs two isolated stacks. Each emits healthy, transient, and sustained probe outcomes to JSON Lines and saves the planned fault intervals in an evaluator directory. It then runs the three fixed alert thresholds and joins predictions with the evaluator record.

```sh
bash examples/otel-demo/validate.sh "$siops_run/upstream" "$siops_run/e2e"
uv run --locked --extra lab siops report "$siops_run/e2e/predictions/a/case-3/2" "$siops_run/incident-report.html"
```

Open `incident-report.html` locally. Candidate links point to the saved query ledger and evidence checksums. Trace dependencies come from the replay bundle and may include spans outside the five evidence queries. The report omits raw log bodies and evaluator records.

Pass `crossover` as the last argument to `validate.sh` to start Product Catalog and its database on each stack. The crossover probes both paths during each episode and alternates the fault target. It takes about eleven minutes after startup. See the [crossover protocol](../../benchmarks/otel_demo_crossover.md).

Pass `expanded` to add Currency and Recommendation on each stack. Their storefront requests produce telemetry and write separate workload records. Use the [expanded query-budget protocol](../../benchmarks/otel_query_coverage.md) to replay the native service order and its rotations.

### Watch the incident as it happens

With the local compose stack running, start the probe recorder and attach the watcher to its append-only log.

```sh
uv run --locked --extra lab python examples/otel-demo/record_probes.py \
  --port "${siops_frontend##*:}" --flags "$SIOPS_FLAG_DIR" --scenario sustained \
  --output "$siops_run/watch-probes" &
recorder=$!
until [ -s "$siops_run/watch-probes/probes.jsonl" ]; do
  kill -0 "$recorder" 2>/dev/null || break
  sleep 1
done
uv run --locked --extra lab siops watch "$siops_run/watch-probes/probes.jsonl" \
  "$SIOPS_OTLP_DIR" "$siops_run/live-triage" --idle-timeout 8
wait "$recorder"
uv run --locked --extra lab siops report "$siops_run/live-triage" "$siops_run/live-report.html"
```

An `opened` event can arrive before the post-alert observations exist. The watcher records a `finished` event when the window has both probe coverage and enough wall time for the Collector to write its batch. `--settle-seconds` adjusts that wait. It is a time allowance, so a slow exporter can still leave telemetry missing. The probe log must stay on one local file without replacement or rotation. Restart into a fresh output directory to replay existing probe events. `--idle-timeout` exits after the producer stops. Windows still waiting at exit remain visible in the summary.
