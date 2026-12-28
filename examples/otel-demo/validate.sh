#!/usr/bin/env bash
# Run the two-session probe-to-RCA evaluation on an isolated local fixture.
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
upstream=$(cd "${1:?pass the OpenTelemetry Demo 3.2.0 checkout}" && pwd)
mkdir "${2:?pass a new results directory}"
output=$(cd "$2" && pwd)
cd "$repo"

if [[ "$(git -C "$upstream" rev-parse HEAD)" != a099e92e31106ccd7466378655365bcafbfd5ccf ]]; then
    printf '%s\n' 'Use the OpenTelemetry Demo 3.2.0 commit.' >&2
    exit 1
fi

export DEMO_VERSION=3.2.0 SIOPS_DEMO_PORT=0
export SIOPS_UID="$(id -u)" SIOPS_GID="$(id -g)"
export SIOPS_COLLECTOR_CONFIG="$repo/examples/otel-demo/collector.yaml"

run_session() (
    name=$1
    shift
    directory=$output/$name
    mkdir -p "$directory/flags" "$directory/otlp"
    cp "$upstream/src/flagd/demo.flagd.json" "$directory/flags/"
    export SIOPS_FLAG_DIR="$directory/flags" SIOPS_OTLP_DIR="$directory/otlp"

    compose() {
        docker compose -p "siops-e2e-$$-$name" --env-file "$upstream/.env" \
            -f "$upstream/compose.yaml" -f "$repo/examples/otel-demo/compose.siops.yaml" "$@"
    }
    trap 'compose down' EXIT
    compose up -d --no-build --wait frontend
    endpoint=$(compose port frontend 8080)
    number=0
    for scenario in "$@"; do
        number=$((number + 1))
        uv run --locked --extra lab python examples/otel-demo/record_probes.py \
            --port "${endpoint##*:}" --flags "$SIOPS_FLAG_DIR" --scenario "$scenario" \
            --output "$directory/case-$number"
        printf 'Recorded %s / case-%s\n' "$name" "$number"
    done
    sleep 5
)

run_session a sham transient sustained > "$output/a.log" 2>&1 &
first=$!
run_session b sustained sham transient > "$output/b.log" 2>&1 &
second=$!
status=0
wait "$first" || status=1
wait "$second" || status=1
if [[ "$status" != 0 ]]; then
    printf 'Collection failed. Read %s/a.log and %s/b.log.\n' "$output" "$output" >&2
    exit 1
fi

uv run --locked --extra lab python benchmarks/otel_demo_e2e.py predict \
    --source "$output" --output "$output/predictions"
uv run --locked --extra lab python benchmarks/otel_demo_e2e.py score \
    --predictions "$output/predictions" --evaluator "$output" --output "$output/result.json"
