# Spending the fifth query on metrics or traces

The four-service [OpenTelemetry comparison](otel_trace_fallback.md) covered the entire metric inventory in four calls. The expanded fixture tests the same policies when the last call can instead acquire metrics from a service that has not been queried.

## Locked protocol

- Use two new local sessions of OpenTelemetry Demo 3.2.0 with the same seven-episode crossover per session. The eight sustained Cart and Product Catalog injections form the RCA evaluation set. Sham and transient controls are included for detector assessment. Currency and Recommendation run on both stacks. Real storefront requests drive those two paths, and their outcomes are recorded separately from the two detection probe streams.
- Use two consecutive failed probes to detect, 30-second pre- and post-detection windows, raw metric grouping and a budget of five calls. The first four metric calls must match across methods. Fixed uses the fifth call on the next service's metrics. Trace-challenger and trace-fallback use the same rules and trace scorer as the four-service benchmark, including the default to the next metric query when no trace follow-up is selected.
- The native order is Cart, Currency, Flagd, Frontend, Product Catalog and Recommendation. Score the native order as the primary comparison. Also run all six cyclic rotations, with no change to masks, telemetry or detector. Each service appears once in each position for a given incident and mask. This sensitivity analysis exposes the cost of taking the fifth slot away from a previously unqueried service. The primary order and rotations do not use the culprit label.
- Score full telemetry and masks 4101–4105 separately. The same mask applies across all methods and rotations within an incident. A nominal 30% mask hides five of eighteen cells, or 27.8%. After persisting predictions, join with evaluator-only labels. Count abstentions and missed detections as incorrect. Report Top-1, MRR, paired rescues and harms, ranks emitted and whether a culprit query received an `ok` response. Report the rotations by the culprit's metric position as well as in aggregate. The native results come from eight incident episodes. Neither repeated masks nor rotations add independent incidents.

## Reproduce

```sh
bash examples/otel-demo/validate.sh "$DEMO_CHECKOUT" "$NEW_OUTPUT" expanded
uv run --locked --extra lab python benchmarks/otel_rca_factorial.py predict \
  --profile inventory --rotation 0 --source "$NEW_OUTPUT/predictions" \
  --output "$NEW_OUTPUT/inventory-native"
uv run --locked --extra lab python benchmarks/otel_rca_factorial.py score \
  --profile inventory --predictions "$NEW_OUTPUT/inventory-native/predictions.json" \
  --evaluator "$NEW_OUTPUT" --output "$NEW_OUTPUT/inventory-native-results.json"
```

For masked evaluation run prediction once per seed for each rotation and pass the five ledgers for that rotation to scoring. Use a distinct prediction directory with an existing parent each time. Rotation 0 uses the native service order.
