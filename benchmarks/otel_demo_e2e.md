# Probe-to-RCA on OpenTelemetry Demo

The [RE2-OB benchmark](re2_ob_robustness.md) begins with a known incident. Here the workflow receives timestamped HTTP probe outcomes and Collector files, detects alerts, then investigates their windows. The evaluator checks predictions after the run. This is a local pilot on one endpoint and one faulty service.

## Protocol

- Two independently started OpenTelemetry Demo 3.2.0 stacks each ran a no-op flag change, a cart flag enabled for 0.8 seconds, and a cart flag enabled for 36 seconds. Session A ran sham, transient and sustained. Session B ran sustained, sham and transient. Each observation included 36 seconds of probe traffic on either side of the flag interval.
- The three detectors used one, two or three consecutive HTTP 5xx or transport failures. Two responses below 500 closed an alert. Gaps longer than ten seconds reset the streak. All variants used the same recorded probe stream.
- The first alert detected during a sustained flag interval counts as a match. Any other alert counts as false under this sustained-incident task. Alerts on transient failures can therefore be false for this task even when the underlying HTTP errors are real.
- For matched alerts, a 30-second baseline and a 30-second incident window surround detection. The fixed investigator has five queries. RCA Top-1 uses all sustained incidents as its denominator, including misses and abstentions. The runner stores the label-free bundle, prediction and verified evidence links for replay.
- Detection delay runs from enabling the flag to the observation that confirms the alert. It includes flag propagation and probe completion. It excludes the subsequent 30-second capture window, Collector flush, and RCA runtime. File-based triage is an event-time replay after collection.

## Two independent executions

| Successive failures | Sustained incidents detected | False alerts | Detection F1 | Median detection delay | False alerts per negative hour | End-to-end Top-1 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 4/4 | 2 | 0.80 | 1.01 s | 8.26 | 4/4 |
| 2 | 4/4 | 1 | 0.89 | 1.71 s | 4.13 | 4/4 |
| 3 | 4/4 | 0 | 1.00 | 2.46 s | 0.00 | 4/4 |

All four sham cases yielded zero HTTP 5xx. The sampled transient bursts contained 0, 1, 0 and 2 failures across the two executions. The sustained cases yielded 49–52 HTTP 500 responses and ranked `cart` first after five queries at all thresholds. The default of two failures paged on the two-probe transient. Three failures avoided both transient alerts and increased the pooled median detection delay by 0.75 seconds relative to two. Negative exposure totaled 871 seconds. The hourly false-alert statistic scales that exposure and is unstable at this sample size. This experiment cannot estimate production precision or compare detectors across incident types.

## Reproduce

Use the [OpenTelemetry Demo walkthrough](../examples/otel-demo/README.md#reproduce-probe-driven-detection-and-investigation) to run both sessions, generate predictions and score them. Retain probes and OTLP exports if you need to compare thresholds again without collecting new traffic.

The [RCAEval paper](https://arxiv.org/abs/2412.17015) and [OpenRCA](https://proceedings.iclr.cc/paper_files/paper/2025/hash/d29b8d53678015079e1d245c023e49d2-Abstract-Conference.html) describe known-failure RCA protocols. For longer real-world traffic, the detector here leaves SLO burn rate unmodeled. A multi-window SLO baseline would provide a comparator for sustained lower-error-rate failures. [The Site Reliability Workbook](https://sre.google/workbook/alerting-on-slos/)
