# Cart and Product Catalog crossover

This experiment extends the [single-route cart pilot](otel_demo_e2e.md) to a second service in the same OpenTelemetry Demo 3.2.0 application. Both storefront probes run in every observation window, including when either downstream service fails. The shared frontend and healthy downstream service provide plausible competing diagnoses.

## Protocol

- Start two separate stacks. Each stack runs one sham, two 0.8-second transients and four 36-second sustained injections, with two sustained injections per service. Stack A starts sham and stack B starts with a cart fault. The [reproduction script](../examples/otel-demo/validate.sh) defines both orders.
- Each episode records 36 seconds before and after the flag interval. The cart probe uses a dedicated local cart fixture. The catalog probe requests the documented product over the storefront. Only the selected feature flag is changed. [OpenTelemetry Demo feature flags](https://opentelemetry.io/docs/demo/feature-flags/)
- Compare 1, 2 and 3 successive 5xx or failed probes, with two good responses to close an alert and a ten-second inter-probe gap reset. Each investigation uses 30 seconds on either side of detection and the fixed five-query schedule. The affected probe identity and culprit are used only after writing the predictions.
- One alert on the affected probe during a sustained flag interval is a detection. Alerts on the unaffected probe or on controls count as false for this task. Report negative exposure in endpoint-hours, because two probe streams run concurrently. All sustained injections count in end-to-end Top-1 and MRR, with zero credit for misses or abstentions.
- For the metric audit, reconstruct the ranker inputs from verified query artifacts. Read trace status from the replay bundle afterward to locate potential evidence outside the query budget. Full-bundle traces do not change the primary score.

## Results

| Consecutive failures | Detected | False alerts | Detection F1 | Median detection delay | Cart Top-1 | Product Catalog Top-1 | End-to-end MRR |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 8/8 | 4 | 0.80 | 0.99 s | 4/4 | 2/4 | 0.875 |
| 2 | 8/8 | 4 | 0.80 | 1.58 s | 4/4 | 2/4 | 0.875 |
| 3 | 8/8 | 0 | 1.00 | 2.19 s | 4/4 | 2/4 | 0.875 |

The four transient episodes each triggered the one- and two-failure settings. The sham episodes and unaffected probes produced no alerts. Negative exposure was 0.643 endpoint-hours, yielding 6.22 false alerts per negative endpoint-hour at thresholds 1 and 2 and zero at 3. Three failures reduced alerts from the controlled transients at a median detection cost of 0.61 seconds versus two. The sample is too small to estimate production false-alert rates.

### Evidence audit at the two-failure default

All eight matched incidents used five queries and obtained metrics from the true culprit. Both catalog misses occurred in session A, with catalog ranked second. Healthy cart runtime shifts exceeded the catalog's largest SDK metric changes.

| Catalog episode | Cart's strongest metric | Cart score | Catalog's strongest metric | Catalog score |
| --- | --- | ---: | --- | ---: |
| A / case-3 | `dotnet.monitor.lock_contentions` | 1.872 | `otel.sdk.exporter.metric_data_point.exported` | 1.236 |
| A / case-6 | `dotnet.gc.last_collection.heap.fragmentation.size` | 1.350 | `otel.sdk.exporter.log.exported` | 0.843 |

Neither missed incident queried traces. In each incident window the replay bundle contained 63 spans marked ERROR from Product Catalog, 252 from its frontend caller and zero from Cart. Raw error-span volume can therefore favor the caller. The metric audit also found RPC series with multiple attribute sets at shared sample times. The current detector groups by name, unit and time, so only one value survives for each such sample. The audit identifies two follow-up factors: preserving labeled metric series and reserving trace queries under the same tool budget. It does not measure their effect on ranking.

### Live timing

One Product Catalog and one Cart run were also followed in real time. The watcher published the opening event 29 and 334 ms after the confirming probe, respectively. It completed RCA 35.41 and 35.61 seconds after confirmation, including the 30-second observation window and five-second settling allowance. The saved investigations matched post-run replay on candidates, query outcomes and evidence IDs. Per-call elapsed times varied.

## Reproduce

```sh
bash examples/otel-demo/validate.sh "$DEMO_CHECKOUT" "$NEW_OUTPUT" crossover
uv run --locked --extra lab python benchmarks/otel_demo_e2e.py audit \
  --predictions "$NEW_OUTPUT/predictions" --results "$NEW_OUTPUT/result.json" \
  --output "$NEW_OUTPUT/audit.json"
```
