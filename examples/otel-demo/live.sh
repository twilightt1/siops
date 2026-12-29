#!/usr/bin/env bash
# Start a local cart demo, capture one alert, then replay the export after shutdown.
set -euo pipefail

if [[ $# != 2 ]]; then
    printf 'Usage: bash %s OPENTELEMETRY_DEMO_CHECKOUT NEW_OUTPUT_DIRECTORY\n' "$0" >&2
    exit 2
fi

example=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
upstream=$(cd "$1" && pwd -P)
if [[ "$(git -C "$upstream" rev-parse HEAD)" != a099e92e31106ccd7466378655365bcafbfd5ccf ]]; then
    printf 'Use the OpenTelemetry Demo 3.2.0 checkout.\n' >&2
    exit 2
fi

command -v python >/dev/null
command -v siops >/dev/null
docker compose version >/dev/null
mkdir "$2"
output=$(cd "$2" && pwd -P)
mkdir "$output/otlp" "$output/flags"
cp "$upstream/src/flagd/demo.flagd.json" "$output/flags/"

export DEMO_VERSION=3.2.0 SIOPS_DEMO_PORT=0
export SIOPS_UID="$(id -u)" SIOPS_GID="$(id -g)"
export SIOPS_OTLP_DIR="$output/otlp" SIOPS_FLAG_DIR="$output/flags"
export SIOPS_COLLECTOR_CONFIG="$example/collector.yaml"
project="siops-live-$(python -c 'from uuid import uuid4; print(uuid4().hex[:12])')"

compose() {
    docker compose -p "$project" --env-file "$upstream/.env" \
        -f "$upstream/compose.yaml" -f "$example/compose.siops.yaml" "$@"
}

recorder=""
watcher=""
stack_started=0
stop_stack() {
    compose logs --no-color > "$output/compose.log" 2>&1 || true
    compose down --volumes --timeout 10
}
cleanup() {
    local status=$?
    trap - EXIT INT TERM
    for child in "$watcher" "$recorder"; do
        if [[ -n "$child" ]]; then
            kill "$child" 2>/dev/null || true
            wait "$child" 2>/dev/null || true
        fi
    done
    if (( stack_started )); then
        stop_stack || status=1
    fi
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

printf 'Starting local OpenTelemetry Demo (%s)\n' "$project"
stack_started=1
compose up --detach --no-build --wait --wait-timeout 120 frontend
endpoint=$(compose port frontend 8080)
port=${endpoint##*:}
python - "$port" "$example" <<'PY'
import sys
from http.client import HTTPException
from time import monotonic, sleep

sys.path.insert(0, sys.argv[2])
from run_cart_incident import call

deadline = monotonic() + 30
while monotonic() < deadline:
    try:
        if call(int(sys.argv[1])) == 204:
            break
    except (OSError, HTTPException):
        pass
    sleep(1)
else:
    raise SystemExit("The local cart service did not become ready.")
PY

printf 'Recording healthy, failing, and recovered cart requests\n'
python "$example/record_probes.py" --port "$port" --flags "$SIOPS_FLAG_DIR" \
    --scenario sustained --output "$output/probes" &
recorder=$!
probe_file="$output/probes/probes.jsonl"
for ((attempt = 0; attempt < 200; attempt++)); do
    if [[ -s "$probe_file" ]]; then
        break
    fi
    kill -0 "$recorder" 2>/dev/null || break
    sleep 0.1
done
if [[ ! -s "$probe_file" ]]; then
    printf 'The probe recorder did not create a probe stream.\n' >&2
    exit 1
fi

siops watch "$probe_file" "$SIOPS_OTLP_DIR" "$output/triage" \
    --idle-timeout 12 > "$output/events.jsonl" &
watcher=$!
wait "$recorder"
recorder=""
wait "$watcher"
watcher=""

alert=$(python - "$output/triage/triage.json" <<'PY'
import json
import sys
from pathlib import Path

entries = json.loads(Path(sys.argv[1]).read_bytes())["entries"]
complete = [entry for entry in entries if entry["status"] == "investigated"]
if len(complete) != 1:
    raise SystemExit(f"Expected one completed alert, found {len(complete)}.")
print(complete[0]["incident_id"])
PY
)

siops export "$output/triage" "$output/incident.zip"
stop_stack
stack_started=0

printf 'Replaying the exported alert with the stack stopped\n'
siops unpack "$output/incident.zip" "$output/received"
siops replay "$output/received" "$alert" "$output/replay-evidence" > "$output/replay.json"

python - "$output" <<'PY'
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
replay = json.loads((root / "replay.json").read_bytes())
truth = json.loads((root / "probes/evaluator/truth.json").read_bytes())
report = replay["investigation"]
if len(report["calls"]) != 5:
    raise SystemExit("Expected five queries in the replay ledger.")
if report["abstained"] or not report["candidates"]:
    raise SystemExit("The replay did not rank a cause.")
top = report["candidates"][0]["service"]["name"]
if top != truth["culprit"]:
    raise SystemExit(f"Ranked {top} first, expected {truth['culprit']}.")
print(f"Ranked {top} first and matched {len(report['calls'])} replay queries.")
print(root / "received/report.html")
print(root / "incident.zip")
PY
