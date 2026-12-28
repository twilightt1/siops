#!/usr/bin/env bash
# Run the two-session probe-to-RCA evaluation on an isolated local fixture.
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
upstream=$(cd "${1:?pass the OpenTelemetry Demo 3.2.0 checkout}" && pwd)
mkdir "${2:?pass a new results directory}"
output=$(cd "$2" && pwd)
profile=${3:-cart}
case "$profile" in cart|crossover|expanded) ;; *) printf 'Unknown profile: %s\n' "$profile" >&2; exit 1 ;; esac
evaluation_profile=$profile
if [[ "$profile" == expanded ]]; then
    evaluation_profile=crossover
fi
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
        overlays=(-f "$repo/examples/otel-demo/compose.siops.yaml")
        if [[ "$evaluation_profile" == crossover ]]; then
            overlays+=(-f "$repo/examples/otel-demo/compose.crossover.yaml")
        fi
        if [[ "$profile" == expanded ]]; then
            overlays+=(-f "$repo/examples/otel-demo/compose.expanded.yaml")
        fi
        docker compose -p "siops-e2e-$$-$name" --env-file "$upstream/.env" \
            -f "$upstream/compose.yaml" "${overlays[@]}" "$@"
    }
    trap 'compose down' EXIT
    compose up -d --no-build --wait frontend
    endpoint=$(compose port frontend 8080)
    number=0
    for scenario in "$@"; do
        number=$((number + 1))
        options=()
        if [[ "$evaluation_profile" == crossover ]]; then
            options=(--target "${scenario%:*}")
            scenario=${scenario#*:}
        fi
        if [[ "$profile" == expanded ]]; then
            options+=(--expanded-workload)
        fi
        uv run --locked --extra lab python examples/otel-demo/record_probes.py \
            --port "${endpoint##*:}" --flags "$SIOPS_FLAG_DIR" --scenario "$scenario" \
            --output "$directory/case-$number" "${options[@]}"
        printf 'Recorded %s / case-%s\n' "$name" "$number"
    done
    sleep 5
)

if [[ "$evaluation_profile" == crossover ]]; then
    order_a=(cart:sham cart:transient product-catalog:sustained cart:sustained product-catalog:transient product-catalog:sustained cart:sustained)
    order_b=(cart:sustained product-catalog:transient product-catalog:sustained cart:sham cart:transient cart:sustained product-catalog:sustained)
else
    order_a=(sham transient sustained)
    order_b=(sustained sham transient)
fi
run_session a "${order_a[@]}" > "$output/a.log" 2>&1 &
first=$!
run_session b "${order_b[@]}" > "$output/b.log" 2>&1 &
second=$!
status=0
wait "$first" || status=1
wait "$second" || status=1
if [[ "$status" != 0 ]]; then
    printf 'Collection failed. Read %s/a.log and %s/b.log.\n' "$output" "$output" >&2
    exit 1
fi

uv run --locked --extra lab python benchmarks/otel_demo_e2e.py predict \
    --source "$output" --output "$output/predictions" --profile "$evaluation_profile"
uv run --locked --extra lab python benchmarks/otel_demo_e2e.py score \
    --predictions "$output/predictions" --evaluator "$output" --output "$output/result.json" \
    --profile "$evaluation_profile"
