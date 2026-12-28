# Probe-to-RCA on OpenTelemetry Demo

The [RE2-OB benchmark](re2_ob_robustness.md) begins with a known incident. Here the workflow receives timestamped HTTP probe outcomes and Collector files, detects alerts, then investigates their windows. The evaluator checks predictions after the run. This is a local pilot on one endpoint and one faulty service.

## Protocol

- Two independently started OpenTelemetry Demo 3.2.0 stacks each ran a no-op flag change, a cart flag enabled for 0.8 seconds, and a cart flag enabled for 36 seconds. Session A ran sham, transient and sustained. Session B ran sustained, sham and transient. Each observation included 36 seconds of probe traffic on either side of the flag interval.
- The three detectors used one, two or three consecutive HTTP 5xx or transport failures. Two responses below 500 closed an alert. Gaps longer than ten seconds reset the streak. All variants used the same recorded probe stream.
- The first alert detected during a sustained flag interval counts as a match. Any other alert counts as false under this sustained-incident task. Alerts on transient failures can therefore be false for this task even when the underlying HTTP errors are real.
- For matched alerts, a 30-second baseline and a 30-second incident window surround detection. The fixed investigator has five queries. RCA Top-1 uses all sustained incidents as its denominator, including misses and abstentions. The runner stores the label-free bundle, prediction and verified evidence links for replay.
- Detection delay runs from enabling the flag to the observation that confirms the alert. It includes flag propagation and probe completion. It excludes the subsequent 30-second capture window, Collector flush, and RCA runtime. File-based triage is an event-time replay after collection.

## First paired run

| Successive failures | Sustained incidents detected | False alerts | Detection F1 | Median detection delay | False alerts per negative hour | End-to-end Top-1 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 2/2 | 1 | 0.80 | 1.18 s | 8.27 | 2/2 |
| 2 | 2/2 | 0 | 1.00 | 1.99 s | 0.00 | 2/2 |
| 3 | 2/2 | 0 | 1.00 | 2.78 s | 0.00 | 2/2 |

The two sham runs yielded zero HTTP 5xx. One transient yielded no sampled failure and the other yielded one, triggering the one-failure detector. The sustained runs yielded 50 and 51 HTTP 500 responses. Both sustained incidents ranked `cart` first after five queries at all thresholds. The negative exposure was 435 seconds. The hourly false-alert statistic scales that exposure and is unstable at this sample size. The results support two failures as a practical pilot default on this traffic pattern. They do not estimate production precision or compare detectors across incident types.

## Reproduce

Use the [OpenTelemetry Demo walkthrough](../examples/otel-demo/README.md#reproduce-probe-driven-detection-and-investigation) to run both sessions, generate predictions and score them. Retain probes and OTLP exports if you need to compare thresholds again without collecting new traffic.

The [RCAEval paper](https://arxiv.org/abs/2412.17015) and [OpenRCA](https://proceedings.iclr.cc/paper_files/paper/2025/hash/d29b8d53678015079e1d245c023e49d2-Abstract-Conference.html) describe known-failure RCA protocols. For longer real-world traffic, the detector here leaves SLO burn rate unmodeled. A multi-window SLO baseline would provide a comparator for sustained lower-error-rate failures. [The Site Reliability Workbook](https://sre.google/workbook/alerting-on-slos/)
