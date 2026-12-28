# Trace follow-up when a metric query is unavailable

The [five-query factorial](otel_rca_factorial.md) found a reliable benefit from tracing the metric runner-up on this fixture. It also found 14 of 17 remaining masked misses with unavailable culprit metrics and no trace query to that service. The fallback tests redirecting the final call to a single observed unavailable service.

## Locked protocol

- Compare fixed, trace-challenger, and trace-fallback on eight saved sustained Cart and Product Catalog incidents and eight fresh sustained incidents across two new stacks. Use the pinned crossover setup, two consecutive failures to detect, and 30-second windows on either side of detection.
- All policies share the first four queries, raw metrics grouped by name and unit, a five-call budget and a 30-second RCA timeout. The fallback substitutes a trace query for the challenger only when exactly one earlier metrics call was explicitly unavailable and its traces have not already been queried. When two services are unavailable the challenger keeps the last slot. Empty, truncated, and failed tool results do not count as explicit unavailability.
- The trace score uses the same smoothed error odds with an observed error fraction increase across the two windows. It requires at least four distinct traces per window. An unavailable or insufficient result adds no score.
- The confirmation phase tests full telemetry and five shared seed masks, 4101–4105, with the same seed derivation as the factorial. The nominal 30% mask selects three of twelve cells on a four-service bundle, or 25% actual missingness. Scoring uses the eight sustained episodes, or 40 repeated incident-mask pairs, and counts abstention as incorrect.

## Saved cohort

| Policy | Full Top-1 | Full MRR | Masked Top-1 | Masked MRR | Masked rescued / harmed vs challenger |
| --- | ---: | ---: | ---: | ---: | ---: |
| Fixed | 5/8 | 0.8125 | 18/40 | 0.5500 | 0 / 5 |
| Trace-challenger | 8/8 | 1.0000 | 23/40 | 0.6125 | 0 / 0 |
| Trace-fallback | 8/8 | 1.0000 | 23/40 | 0.6500 | 2 / 2 |

The fallback redirected 19 final calls. Six went to the culprit, and eight of the replacement trace queries were unavailable. It promoted two previously unranked culprits to first and one to second. It also displaced two correctly targeted challenger calls, moving both culprits from first to second. This explains the higher MRR and unchanged Top-1. The saved cohort informed the question, so its results are descriptive.

## Fresh confirmation

Two new OpenTelemetry Demo 3.2.0 sessions yielded eight sustained faults across Cart and Product Catalog. The two-failure alert threshold opened an investigation for all eight. The identical first four calls were checked on every full and masked replay.

| Policy | Full Top-1 | Full MRR | Masked Top-1 | Masked MRR | Masked rescued / harmed vs challenger |
| --- | ---: | ---: | ---: | ---: | ---: |
| Fixed | 5/8 | 0.8125 | 18/40 | 0.5500 | 0 / 5 |
| Trace-challenger | 8/8 | 1.0000 | 23/40 | 0.6125 | 0 / 0 |
| Trace-fallback | 8/8 | 1.0000 | 22/40 | 0.6333 | 2 / 3 |

The fallback again redirected 19 final calls. Six targeted the culprit and eight replacement trace queries were unavailable. The two rescues elevated previously unranked Cart and Product Catalog culprits to first. All three harms displaced an available trace query to the culprit with a query to frontend and the culprit moved to second. Two replacements were unavailable. One returned frontend traces. Each service had 20 masked rows. Top-1 held at 13/20 for Cart and fell from 10/20 to 9/20 for Product Catalog.

Among rows with unchanged Top-1 correctness, one previously unranked Cart culprit rose to second and one Product Catalog culprit fell from second to third. The 40 masked rows share eight incident episodes and use the same mask seed schedule as the saved cohort. The result supports keeping the fallback opt-in and the fixed policy as the CLI default. [Public scored rows and summary](https://github.com/twilightt1/siops/releases/download/v0.1.0a5/otel-trace-fallback-results.json)

## Reproduce

```sh
bash examples/otel-demo/validate.sh "$DEMO_CHECKOUT" "$NEW_OUTPUT" crossover
uv run --locked --extra lab python benchmarks/otel_rca_factorial.py predict \
  --profile availability --source "$NEW_OUTPUT/predictions" \
  --output "$NEW_OUTPUT/availability"
uv run --locked --extra lab python benchmarks/otel_rca_factorial.py score \
  --profile availability --predictions "$NEW_OUTPUT/availability/predictions.json" \
  --evaluator "$NEW_OUTPUT" --output "$NEW_OUTPUT/availability-results.json"
```

For masked evaluation, run prediction separately with each `--mask-seed`, then pass all five ledgers to scoring with repeated `--predictions` options. Create the parent directory for each prediction output before starting. The script saves tool targets, tool status and evidence IDs. The evaluator reads the fault labels after prediction.
