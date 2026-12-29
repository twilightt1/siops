# SIOps research report

SIOps investigates a suspected microservice incident under a fixed query budget and saves the evidence behind each call. The alpha pairs an offline replay protocol with a local OpenTelemetry workflow that detects an alert, captures its window, investigates it, and generates a shareable report.

## Research questions

1. How much does missing telemetry reduce root-cause ranking accuracy under a five-query budget?
2. Can a targeted trace query improve ranking without increasing the number of calls?
3. Which results reproduce on fresh incidents and which depend on the available signals, service inventory, or evaluation protocol?

## Evidence and evaluation

The [Python protocols](developer-guide.md) normalize metrics, logs, traces and service identity before prediction. A public Incident Bundle stores the observation window and telemetry in Parquet. DuckDB replay and the OpenTelemetry reader use the same half-open event-time windows. The evaluator joins the prediction ledger with labels after the run. For the live lab, probe outcomes open an alert, the watcher waits for the post-alert window and a Collector settling period, and the resulting bundle, query evidence and HTML report can be replayed locally.

| Study | Design and unit | Observed result |
| --- | --- | --- |
| [RE2-OnlineBoutique offline RCA](../benchmarks/re2_ob_offline_rca.md) | 18 held-out incidents in six service–fault groups with full telemetry. BARO and SIOps share case IDs and a service scorer. | Robust temporal ranked 14/18 first at 0.8796 MRR. BARO ranked 4/18 first at 0.5880 MRR. Input windows differ, so this comparison cannot isolate algorithm effects. |
| [Matched RE2-OnlineBoutique metric ranking](../benchmarks/re2_ob_matched_baro.md) | The same 18 cases and 60 seconds on each side of the benchmark marker. Every arm receives the same aligned metric records. | BARO ranked 13/18 first, robust anomaly 11/18, and robust temporal 10/18. |
| [Matched RE2-OnlineBoutique acquisition](../benchmarks/re2_ob_matched_prefix.md) | The same first four calls and one fixed or adaptive final call under four observability conditions. | With 30% cell masking, fixed ranked 24/90 first and adaptive ranked 14/90 first. All 216 paired prefixes matched. |
| [RE2-OnlineBoutique budgeted robustness](../benchmarks/re2_ob_robustness.md) | Same 18 held-out incidents across five masks under 30% nominal missingness. Five calls per policy. | Fixed ranked 24/90 first at 0.2833 MRR. Coverage-first ranked 14/90 first at 0.1722 MRR. Fixed missed the culprit in 45/90 acquisitions. |
| [OpenTelemetry alert detection](../benchmarks/otel_demo_crossover.md) | Eight sustained faults across Cart and Product Catalog, plus transient and healthy controls. Compare two and three consecutive failed probes. | Both settings detected 8/8. Three failures reduced false alerts from four to zero and increased median detection delay from 1.58 s to 2.19 s in this cohort. |
| [OpenTelemetry trace allocation](../benchmarks/otel_rca_factorial.md) | Eight fresh sustained incidents with a matched first four queries. Also replay five paired masks over each case. | Runner-up traces improved Top-1 from 5/8 to 8/8 on full telemetry and from 18/40 to 23/40 under masks. The paired masked gains were five rescues and zero harms. |
| [Availability-aware trace follow-up](../benchmarks/otel_trace_fallback.md) | Same five-query budget and first four calls, comparing a final trace query for a unique service with unavailable metrics against the metric runner-up. Eight new sustained incidents with five masks each. | On the fresh masked cohort, fallback ranked 22/40 first at 0.6333 MRR and challenger ranked 23/40 first at 0.6125 MRR. The fallback rescued two rankings and harmed three. |
| [Metric coverage versus trace follow-up](../benchmarks/otel_query_coverage.md) | Eight fresh sustained incidents on a six-service fixture. Compare the three five-query policies in native order and under six rotations. | With masks in native order, fixed and challenger ranked 28/40 first and fallback ranked 22/40 first. Across rotations, fallback rescued 19 rows with the culprit among the first four services and harmed 18 with the culprit fifth. |

The RE2-OB case splits and scorer follow the [RCAEval benchmark](https://arxiv.org/abs/2412.17015). The live lab measures alert detection and investigation in an instrumented [OpenTelemetry Demo](https://opentelemetry.io/docs/demo/) deployment. Detection delay ends at the confirming probe. Time to RCA also includes the post-alert capture window and the Collector settling period.

## Cost, coverage and failure modes

The bounded deterministic policies share the same tool-call and record limits. The RE2-OB report includes unavailable-call counts, emitted-ranking coverage, and risk–coverage curves. Its wall-clock measurements describe the local replay setup. The optional model comparison uses equal rendered evidence and separately records token usage, abstentions and interpretation latency. The model result is a test of interpretation over the logged bundle.

Availability materially changes what a ranker can infer. In the masked Cart/Catalog confirmation, 14 of the 17 runner-up trace misses had unavailable culprit metrics and never queried that culprit's traces. The other three queried culprit traces and received unavailable results. When the experiment preserved metric attributes, a large background shift in a healthy Cart series prevented one otherwise rescued diagnosis. These cases show why ranking and evidence acquisition need separate ablations.

The two applications and small known fault cohorts limit external validity. Mask seeds and order rotations are paired within an incident. The 240 masked rows in the expanded OpenTelemetry comparison still represent eight independent incident episodes. The four-service fixture can query all service metrics in four calls. The six-service rotations show that redirecting the fifth query can hide the culprit from the ranker even with full telemetry. Watcher results also depend on the emitted signals and successful Collector writes within the observation window.

## Reproduce

Use the [offline quick start](../README.md#install-the-alpha) to verify installation and evidence files. The linked benchmark reports specify case splits, versioned inputs, seed rules, and separate prediction and scoring commands. The [OpenTelemetry lab guide](../examples/otel-demo/README.md) provides the local fault and replay workflow.

The [six-service probe replay archive](../benchmarks/otel_query_coverage.md#replay-from-the-probe-stream) reruns detection at all three thresholds and the frozen RCA comparison from published inputs. Download the labels separately after predictions are written.

The 33-second walkthrough shows watcher events, the HTML report, and replay validation on an actual Product Catalog incident captured with `trace-challenger` in alpha 4. [Download the walkthrough](https://github.com/twilightt1/siops/releases/download/v0.1.0a5/siops-incident-walkthrough.mp4)
