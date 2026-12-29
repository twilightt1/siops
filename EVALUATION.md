# Evaluation

SIOps measures two different outcomes. Known-incident localization takes an
alert time or a benchmark event marker as input. End-to-end evaluation runs
the alert detector and includes missed incidents, false alerts, and delays.
Use the end-to-end score for claims about the full workflow.

## Known-incident localization

| Evaluation | Inputs and controls | Reproduction |
| --- | --- | --- |
| Offline statistical, temporal, graph, and Isolation Forest ranking | Frozen RE2-OnlineBoutique test split. The historical BARO comparison uses the same cases and scorer with different access windows. | [Offline RCA](benchmarks/re2_ob_offline_rca.md) |
| Matched-access BARO | Pinned upstream BARO ranker and SIOps statistical and temporal rankers receive the same reference and incident metrics. | [Matched BARO](benchmarks/re2_ob_matched_baro.md) |
| Five-query robustness and interpretation | Native data, seeded masks and modality removal. Deterministic and local model arms use a shared acquisition ledger for the interpretation comparison. | [Robustness and local model results](benchmarks/re2_ob_robustness.md) |
| Matched fifth-query comparison | Shared four-call prefix, same candidate scoring, and paired independent-cell masks, service-clustered masks, or simulated metric delay. | [Matched prefix](benchmarks/re2_ob_matched_prefix.md) |

Preserve the source revision and prediction manifest with every run. The
benchmark predictor reads opaque bundles and saves a complete ledger.
Where an agent arm writes query evidence, run `siops benchmark verify` before
independent scoring. The scorer reports Top-1, Top-3, Top-5, MRR, operational
Top-1, emission coverage, and selective accuracy. It also reports attempted
queries, query outcomes, records, wall time, and local model tokens where
available. [CLI workflow](README.md#benchmark-replay)

Use the official RCAEval scoring export when comparing with published RCAEval
results. Record the candidate inventory, the actual telemetry window, and the
input that each method can read. Ranker results on full metrics and online
agents on five bounded reads answer different experimental questions.
[Official scorer export](README.md#score-with-the-official-rcaeval-evaluator)

## End-to-end detection and investigation

The OpenTelemetry Demo produces local probe outcomes and metrics, logs, and
traces. Use all monitored runs, including healthy controls and runs with no
alert, to evaluate detection precision, recall, F1, and delay. Assess ranking
conditional on an alert and across all labelled incidents. Distinguish alert
delay from post-alert capture and investigation time. [Detection protocol](benchmarks/otel_demo_crossover.md) · [Live fixture](examples/otel-demo/README.md)

## Interpretation

Equivalent tool counts can conceal different response volumes and backend
work. Keep the query menu and record caps fixed in policy comparisons, and
record observed availability and response size. Verify cited artifacts against
their query and service. Use labelled causes or adjudicated claims for
evidential correctness.

Report repeated masks within each incident and uncertainty over independent
service–fault groups. Cross-application transfer remains an open question for the published RE2-OB and lab results. A matched graph-informed policy
comparison and evaluation on a fresh application remain part of the
[confirmation study](RESEARCH.md#proposed-confirmation-study).
