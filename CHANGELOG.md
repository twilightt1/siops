# Changelog

## 0.1.0a2

- Added `siops triage` to detect and group failures from HTTP probes, capture bounded telemetry, and run a fixed-budget investigation.
- Added `siops report` for offline HTML alert details, candidate evidence verification and trace dependencies.
- Added reproducible local OpenTelemetry sessions with sham, transient and sustained failures and separate detection and RCA scoring.

Triage runs from recorded probes and flushed Collector files. The alert scorecard covers one demo failure type with a small number of episodes.

## 0.1.0a1

- Added the SIOps CLI for inspecting Incident Bundles, running offline RCA, executing bounded investigations, and capturing Collector OTLP files.
- Added normalized metrics, logs and traces, a RCAEval RE2-OB adapter, Parquet export, DuckDB replay, and deterministic service × modality masks.
- Added robust and Isolation Forest detectors, anomaly, graph and temporal rankers, and paired benchmarks with separate evaluator labels.
- Added fixed, adaptive, and coverage-first schedules, audited evidence artifacts, and optional local Ollama reasoning with citation verification.
- Added a dataset-free quickstart, a local OpenTelemetry Demo scenario, and Python 3.11 and 3.12 CI.

Fixed scheduling remains the default. Under a 30% mask with five queries on 18 held-out RE2-OB incidents and five seeds, fixed achieved 24/90 Top-1 and coverage-first achieved 14/90. On the matched 18-case comparison at seed 4101, hybrid matched the deterministic fixed result of 4/18 and used extra local model compute. These measurements cover one microservice application and a grouped benchmark split. See the [benchmark protocol and results](benchmarks/re2_ob_robustness.md).

The alpha targets research and local reproduction. Model output and detector rankings can name the wrong service. Source telemetry, evidence stores, and evaluator files may contain sensitive data and should be reviewed before distribution.
