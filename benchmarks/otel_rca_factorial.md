# Metric attributes and trace allocation under five queries

The [Cart and Product Catalog crossover](otel_demo_crossover.md) detected all sustained faults, but two Catalog cases ranked healthy Cart first. The fixed agent queried the right metrics before both misses. This experiment compares metric series grouping and the use of the fifth query under the same detection and RCA budgets.

## Design

- Replay the existing crossover as development. Collect the same two-session schedule on fresh stacks for confirmation. The fresh sessions use the two-failure alert detector, 30-second windows on each side of detection, a 30-second RCA timeout, and five queries. Score all sustained injections and count misses or abstentions as incorrect.
- The metric factor either groups by metric name and unit as in the original agent or preserves the complete point attributes as well. Both use the same robust shift formula, require three samples in each window, and use the maximum observed metric shift.
- The query factor retains the default order or uses the final slot for traces from the runner-up according to the original metric scores. The latter keeps the trace target independent of the metric factor. It adds the positive change in Laplace-smoothed error odds, counting a trace once if any of that service's sampled spans has OTLP status ERROR. It requires four unique traces in each window and a higher observed error fraction. This prevents a shift in the number of healthy traces from adding evidence merely through smoothing. A missing, truncated or insufficient result contributes zero.
- The prediction step reads only the two-failure triage summaries and their public bundles. It requires identical acquisition within each pair of metric modes and the same first four calls across schedules. The scoring step reads the fault labels after writing the reports and their evidence.
- After the primary unmasked comparison, sample five paired service-by-modality masks with seeds 4101–4105. The case seed is 100 times the base seed plus the case's ordinal in the two-session script. The nominal 30% rule masks `floor(0.30 × number of cells)` cells. A four-service OTel bundle loses three of twelve cells or 25% actual coverage. The 40 incident-mask pairs still contain eight unique sustained incidents.

## Development results

| Metric series | Fifth query | Top-1 | MRR | Rescued / harmed vs default |
| --- | --- | ---: | ---: | ---: |
| Name and unit | Default | 6/8 | 0.8750 | 0 / 0 |
| With attributes | Default | 5/8 | 0.7500 | 0 / 1 |
| Name and unit | Runner-up traces | 8/8 | 1.0000 | 2 / 0 |
| With attributes | Runner-up traces | 7/8 | 0.8750 | 2 / 1 |

Both rescues were Catalog incidents. Cart stayed at 4/4 in every arm. In the harmed Catalog case, preserving attributes raised the healthy Cart score from 0.916 to 3.045, tying the true culprit and causing abstention. In the trace arm the healthy Cart query did not break that tie. The development results are descriptive, because the saved crossover informed the experimental question.

With masked development telemetry, raw fixed reached 21/40 Top-1 and 0.5875 MRR. The raw metric trace arm reached 24/40 and 0.6250 MRR, with three rescues and zero harms. Preserving attributes led to 19/40 with the fixed schedule and 22/40 with the trace schedule.

## Fresh confirmation

Two new stacks supplied eight sustained injections. All eight opened an alert under the locked two-failure threshold. Top-1 counts below use all confirmed injections, including any abstentions.

| Metric series | Fifth query | Full Top-1 | Full MRR | Full rescued / harmed | Masked Top-1 | Masked MRR | Masked rescued / harmed |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Name and unit | Default | 5/8 | 0.8125 | 0 / 0 | 18/40 | 0.5500 | 0 / 0 |
| With attributes | Default | 5/8 | 0.8125 | 0 / 0 | 18/40 | 0.5500 | 0 / 0 |
| Name and unit | Runner-up traces | 8/8 | 1.0000 | 3 / 0 | 23/40 | 0.6125 | 5 / 0 |
| With attributes | Runner-up traces | 7/8 | 0.9375 | 2 / 0 | 22/40 | 0.6000 | 4 / 0 |

The raw trace arm rescued two Catalog cases and one Cart case on full telemetry. It rescued three Catalog and two Cart incident-mask pairs. A treatment watcher for one Catalog run selected Catalog traces on call five, ranked it first, and produced the same evidence IDs and ranks when replayed.

The Catalog miss in the combined, unmasked arm illustrates a ranker problem. Preserving attributes raised healthy Cart's `dotnet.gc.last_collection.heap.size` shift to 32.070, above Catalog's score of 8.440 even after trace evidence. The collapsed Cart score was 2.037. Within-series scoring fixes one collision, but taking a maximum across every dimension can still overreact to background runtime metrics.

For the raw trace arm under masks, 14 of the 17 remaining misses had unavailable culprit metrics and never obtained a trace query for the culprit. In the other three, culprit metrics were available and the requested culprit traces were unavailable. The next acquisition comparison can use the same budget to contrast a trace follow-up on the raw runner-up with spending that slot on a service whose metrics were unavailable.

## Reproduce

```sh
bash examples/otel-demo/validate.sh "$DEMO_CHECKOUT" "$NEW_OUTPUT" crossover
uv run --locked --extra lab python benchmarks/otel_rca_factorial.py predict \
  --source "$NEW_OUTPUT/predictions" --output "$NEW_OUTPUT/factorial"
uv run --locked --extra lab python benchmarks/otel_rca_factorial.py score \
  --predictions "$NEW_OUTPUT/factorial/predictions.json" \
  --evaluator "$NEW_OUTPUT" --output "$NEW_OUTPUT/factorial-results.json"
```

For the masked comparison, pass one `--mask-seed` per prediction run and combine the resulting ledgers by repeating `--predictions` at scoring.

Both cohorts use one application and the same two fault types. The four-service telemetry inventory lets the initial four queries ask every service for metrics. In a larger inventory, reserving a query for traces can leave an extra service unqueried. The crossover does not estimate that trade-off.
