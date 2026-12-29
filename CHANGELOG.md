# Changelog

## 0.1.0a42

- Benchmark verification checks each query outcome and late count against the saved ledger.
- Incident archive unpacking checks the total expanded size before extraction. The default is 1 GiB, configurable with `--max-bytes`.
- The replay workflow generates a neutral fixture locally. It covers detection, archive replay, bounded evidence queries and scoring without historical release downloads.
- Live Cart CI covers runtime changes on pull requests. Release smoke checks select published artifacts for workflow changes.

## 0.1.0a41

- Added `siops benchmark verify` to check query artifacts and candidate citations using the prediction run directory.
- Added Top-3 and Top-5 to benchmark scores and HTML reports. Score files now use schema 0.3. The report reader still accepts earlier score files.
- Added matched-access RE2-OnlineBoutique protocols for the fifth-query comparison and the published BARO ranker.

## 0.1.0a40

- Added the `telemetry` extra for capture, report, and deterministic replay with DuckDB and PyArrow. The `lab` extra still includes those dependencies and scikit-learn for Isolation Forest.

## 0.1.0a39

- Added a service dependency view to the offline incident report. Explore each service's observed callers and callees, or inspect the full edge table.

## 0.1.0a38

- Added `siops unpack` to check ZIP contents against the saved hashes and triage ledger before making the report, evidence, and replay bundles available.

## 0.1.0a37

- Added `siops replay` to rerun a saved deterministic triage or watch alert with its recorded settings and compare its queries, evidence, and ranking with the original report.

## 0.1.0a36

- Added `siops demo` to generate a synthetic OpenTelemetry incident, run probe-driven triage, and save an HTML report and a verified replay archive from the installed wheel.

## 0.1.0a35

- Added bounded observation summaries to the scheduler SDK, including reference and incident row counts, latest event timestamps, and truncation for admitted query responses.

## 0.1.0a34

- Added reproducible per-modality arrival delays for replay readers, benchmark conditions, and the offline agent. Benchmark reports show the configured delays.

## 0.1.0a33

- Added `--strip-content` to capture, triage, and watch to remove telemetry content before writing incident bundles and query evidence. Content-stripped live investigations use unfiltered log volume.

## 0.1.0a32

- Added `siops export --strip-content` to remove raw log text, span names, log query filters, and most telemetry attributes from shareable archives while retaining replayable bundles and rehashed query evidence.

## 0.1.0a31

- Added `siops benchmark score-triage` for alert detection, delay, and end-to-end RCA scoring from saved triage or watch summaries and evaluator-only incident windows.

## 0.1.0a30

- Added `siops benchmark prepare-triage` to turn completed watch or triage captures into benchmark inputs with stable case IDs, original alert windows, and a separate evaluator map.

## 0.1.0a29

- Added seeded service-clustered telemetry masks with the same cell-count rule as the existing per-cell masks. Configure them through replay, benchmark manifests, `inspect`, or `agent`.

## 0.1.0a28

- Added per-condition agent query budgets for replaying multiple budgets against the same incidents and masks. Benchmark scoring validates each cap and HTML reports show the configured and actual query counts.

## 0.1.0a27

- Added a Python SDK extension point for selecting the next telemetry query. Each benchmark replay creates its own registered scheduler and preserves the query scope, budget, evidence, and ranking behavior.

## 0.1.0a26

- Added configurable literal log matching or unfiltered log volume to deterministic and model-backed investigations, benchmark manifests, and live triage. Investigations record the selected filter and retain the existing default.

## 0.1.0a25

- Added `siops benchmark fetch-rcaeval` to download a pinned public Parquet cohort, verify source digests, and record an evaluator-only receipt that preparation checks.
- Preserved RCAEval log records with missing message bodies by carrying a missing-message attribute through replay.

## 0.1.0a24

- Added standalone HTML benchmark reports for ranking quality, query costs, local model usage, and paired outcomes. New score files carry the replay settings and pinned model identities needed to interpret the report.

## 0.1.0a23

- Added offline risk–coverage scoring for deterministic agent predictions and an optional minimum score margin for abstention in the SDK, CLI, and benchmark replay. The filter keeps the query history, ranking, and evidence.

## 0.1.0a22

- Benchmark scoring reports selective accuracy at the observed coverage. Supply evaluator-side case groups to report paired Top-1 bootstrap intervals and leave-one-group-out sensitivity across telemetry seeds.

## 0.1.0a21

- Added a configurable initial pass over distinct services for the investigator, benchmark arms, and agent, triage, and watch commands. Fixed and adaptive arms can start with the same metrics queries before following their own policies.

## 0.1.0a20

- Added `siops benchmark export-rcaeval` to join one replay arm, condition and seed to official RCAEval answers and emit matched service predictions and answer files for the upstream evaluator.

## 0.1.0a19

- Added `siops benchmark prepare-rcaeval` for local RE2-OnlineBoutique and RE2/RE3-Sock Shop Parquet cases. It writes opaque Incident Bundles, a ready-to-run benchmark manifest, and separate evaluator labels and case fingerprints. Reuse the evaluator case map to preserve incident IDs on the same source inputs.

## 0.1.0a18

- Added local Ollama `llm-only` and `hybrid` arms to benchmark replay. The ledger stores model digests and evidence-checked conclusions. The scorer reports model outcomes and prompt/completion token totals alongside telemetry costs, and still reads 0.1 prediction ledgers.

## 0.1.0a17

- Added `siops probe` to poll an HTTP endpoint and stream status outcomes directly to `siops watch` or `siops triage`.

## 0.1.0a16

- Added `siops benchmark predict` to replay label-free Incident Bundles under shared telemetry conditions with deterministic agent and snapshot RCA modes.
- Added `siops benchmark score` to report ranking, abstention, read cost, latency, and paired outcomes using a separate label file.

## 0.1.0a15

- Added `--prioritize-service` to `siops triage` and `siops watch`. Each investigation resolves the hints using its captured service inventory and retains the configured query budget.

## 0.1.0a14

- Added a Parquet adapter and Incident Bundle export for RE3-Sock Shop with a separate evaluator label API.

## 0.1.0a13

- Added repeatable `--prioritize-service` hints to `siops agent`. Accepts service names and qualified JSON identities in both deterministic and local-model investigations.

## 0.1.0a12

- Added `--reference-end` to `siops agent` and `siops investigate` so a known reference period can end before the incident starts.

## 0.1.0a11

- Read and export local RCAEval RE2-Sock Shop Parquet cases using recorded metric bounds or an explicit observation window. Ground-truth lookup uses a separate evaluator API.

## 0.1.0a10

- Read uncompressed Collector JSONL across retained timestamped files and the active file when capturing an incident, running triage or following probes.
- Added `siops agent --incident-at` for an explicit alert time inside the bundle. New investigation reports record the actual reference and incident windows.

## 0.1.0a9

- Added `siops verify` to check saved query artifacts and candidate citations from the terminal.
- Added `siops export` to package an offline HTML report, referenced evidence and alert bundles in a ZIP with checksums.
- Included the dependency lockfile and synthetic SDK examples in the source distribution.

## 0.1.0a8

- Published the six-service benchmark's recorded HTTP probes and normalized telemetry timelines. The offline workflow derives alerts from probes and regenerates both the detection and RCA scorecards.
- Added `siops triage --bundle-input` for deriving incident windows from a recorded Parquet bundle. A span that finishes after the window closes stays outside the investigation.

## 0.1.0a7

- Published minimized OpenTelemetry replay inputs and separate evaluator labels for the six-service benchmark.
- Added separate commands to write prediction ledgers and score all six service orders.

The released data reproduces the alpha 6 RCA scorecard. The live fixture remains available for collecting and evaluating a fresh cohort.

## 0.1.0a6

- Added a six-service OpenTelemetry fixture and a reproducible five-query comparison across native and rotated service order.
- Added a runnable ranker extension example, Python type information for SDK users, and a GitHub reproduction report form.

With masks and the native order, fixed and trace-challenger reached 28/40 Top-1. Trace-fallback reached 22/40, with two rescues and eight harms versus fixed. The fixed policy remains the default.

## 0.1.0a5

- Added the opt-in `trace-fallback` policy. The final query can target one service with explicitly unavailable metrics. The five-call budget and fixed default are unchanged.
- Added an availability comparison over saved and fresh OpenTelemetry incidents, a research report covering RCAEval and OpenTelemetry, and a recorded incident replay walkthrough.

On eight fresh incidents with five paired masks each, the fallback reached 22/40 Top-1 and 0.6333 MRR. Trace-challenger reached 23/40 and 0.6125. The fallback rescued two rankings and harmed three.

## 0.1.0a4

- Added the opt-in `trace-challenger` investigation policy and a separate metric attribute grouping option to `agent`, `triage` and `watch`.
- Added a five-query OpenTelemetry factorial with a fresh confirmation cohort, seeded missing-telemetry replay, and audited live-to-replay evidence comparison.

On the fresh two-service fixture, the trace policy with the original metric grouping improved Top-1 from 5/8 to 8/8 on full telemetry and from 18/40 to 23/40 under the paired masks. The fixed policy remains the default.

## 0.1.0a3

- Added `siops watch` to follow local probe streams and publish detection, recovery, and RCA events while the Collector is still running.
- Added a Cart and Product Catalog crossover with paired alert thresholds, a fixed query budget, and an audit of the resulting evidence.
- Added an installed-wheel smoke check for the live CLI and its offline report.

The watcher expects a single append-only probe file and an independently running Collector. The published demo benchmarks cover one application.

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
