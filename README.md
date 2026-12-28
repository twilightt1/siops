# SIOps

SIOps is a Python project for root cause analysis of microservice incidents. The initial package provides an installable command-line entry point and a development workflow for Python 3.11 and 3.12.

## Quick start

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run these commands from the repository root.

```sh
uv sync --locked --python 3.12
uv run --no-sync siops --version
```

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

GitHub Actions runs these checks on Python 3.11 and 3.12. The source distribution includes the package and its smoke tests. Benchmark inputs and experiment recordings stay in the research workspace.

## Read a local RCAEval case

With the `lab` extra installed, call `load_re2_ob_case(directory, incident_id=opaque_id)` from `siops.adapters.rcaeval` for an extracted RE2-OnlineBoutique Parquet case. Use its `incident` and `reader` to query the bounded observation window. The evaluator can call `read_re2_ob_ground_truth` separately with the same ID.

Set `SIOPS_RE2_OB_ROOT` to the local dataset root when running `pytest` to exercise all 90 cases in the snapshot.

Use `export_re2_ob_bundle(source, destination, incident_id=opaque_id)` to write a new bundle. Its manifest and Parquet files contain incident metadata, telemetry and service inventory. Keep the evaluator's label index in a separate directory.

Open a bundle with `ReplayReader.from_bundle(destination)` from `siops.telemetry.replay`. Its queries use half-open UTC windows. An optional timezone-aware `as_of` bounds timestamped records by event time. To compare saved bundles with the source adapter, also set `SIOPS_RE2_OB_BUNDLES` to the bundle root and `SIOPS_RE2_OB_LABELS` to the evaluator's JSON index.

Use `reader.with_missing_telemetry(seed=4101, percent=30)` to open an independent replay variant over the same Parquet files. It samples `floor(percent × service–modality cells / 100)` without replacement. A masked service-specific query returns `unavailable`. Cross-service queries exclude masked rows before applying the limit, and service inventory stays visible. The evaluator can reproduce the mask with `siops.telemetry.missing.sample_missing_cells`.

Inspect one public bundle with the `lab` extra installed.

```sh
uv run --extra lab siops inspect ./incident-0042 --seed 4101
```

The JSON shows the observation window, service inventory, stored row counts and the seed mask totals. `--mask-percent` overrides the default of 30. Skip `--seed` for baseline metadata. Keep ground truth in the separate evaluator index.

## Run offline RCA

```sh
uv run --extra lab siops investigate ./incident-0042 --detector robust --ranker graph
```

The command compares telemetry before and after the observation midpoint. Set `--incident-at` to use another timezone-aware event marker. The detectors are `robust` and `isolation-forest`, and the rankers are `anomaly`, `temporal` and `graph`. JSON output includes ranked services, metric shifts, trace edges and truncation indicators. No API key is required.

Run the deterministic investigation workflow with a query cap and an evidence directory.

```sh
uv run --extra lab siops agent ./incident-0042 --queries 5 --evidence-dir ./run/evidence
```

The default fixed policy uses a preset query order. `--policy adaptive` selects each subsequent query from the evidence received so far. Both use the same evidence scoring. `--mask-seed` applies the 30% replay mask. The report links the observed candidates to saved query responses by artifact ID and records abstention, tool calls and the stop reason. See the [RE2-OB development comparison](benchmarks/re2_ob_agent_dev.md).

`--policy coverage` reserves at least four of every five queries for distinct services when enough candidates exist. For local model reasoning, install the `agent` extra and run Ollama on `127.0.0.1` with a model already installed.

```sh
uv run --extra lab --extra agent siops agent ./incident-0042 --policy coverage \
  --reasoner hybrid --model qwen3.5:9b --evidence-dir ./run/evidence
```

The LangGraph workflow sends compact comparisons to the local model and checks every citation against stored observations. `--reasoner llm-only` uses the same observations with the detector's candidate ranking omitted. `--model-tokens` caps the model context and reported token usage. The workflow abstains when evidence or budget is insufficient.

SIOps is available under the [Apache License, Version 2.0](LICENSE).
