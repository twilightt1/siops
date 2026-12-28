# Deterministic investigation on RE2-OB development

The [18 development cases](re2_ob_dev_ids.json) come from the RFC-0001 validation split. Both policies receive the same bundle and mask for each of five seeds (4101–4105). Each policy has five queries, a 30-second deadline, and an observation window of 60 seconds on either side of the snapshot midpoint. Both start with uniform service priorities and use the same evidence scoring. Predictions and evidence artifacts are written before evaluator labels are read.

| Policy | Top-1 | MRR | Ranked | Queries | Unavailable | Culprit queried | Culprit returned `ok` |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Fixed | 47/90 (52.22%) | 0.5333 | 90/90 | 450 | 124 | 75/90 | 49/90 |
| Adaptive | 6/90 (6.67%) | 0.0667 | 90/90 | 450 | 116 | 10/90 | 6/90 |

The adaptive policy changed the query set in 89/90 incident–seed pairs. It revisited early positive services frequently and used its budget on at most two services in 42 pairs. The fixed policy reached the culprit in 75 pairs compared with 10 for adaptive. This development result supports the fixed CLI default while the adaptive scheduler is evaluated further. Both policies consumed zero model tokens in this deterministic comparison.

## Reproduce

```sh
uv run --extra lab python benchmarks/re2_ob_agent.py predict \
  --bundles "$RE2_OB_BUNDLES" --cases benchmarks/re2_ob_dev_ids.json \
  --output ./agent-dev --jobs 4

uv run python benchmarks/re2_ob_agent.py score \
  --predictions ./agent-dev/predictions.json --labels "$RE2_OB_LABELS" \
  --output ./agent-dev/results.json
```
