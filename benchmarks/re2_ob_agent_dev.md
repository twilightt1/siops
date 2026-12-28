# Deterministic investigation on RE2-OB development

The [18 development cases](re2_ob_dev_ids.json) come from the RFC-0001 validation split. All policies receive the same bundle and 30% mask for each of five seeds (4101–4105). Each policy has five queries, a 30-second deadline, and an observation window of 60 seconds on either side of the snapshot midpoint. They start with uniform service priorities and use the same evidence scoring. Predictions and evidence artifacts are written before evaluator labels are read.

| Policy | Top-1 | MRR | Ranked | Queries | Unavailable | Culprit queried | Culprit returned `ok` |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Fixed | 47/90 (52.22%) | 0.5333 | 90/90 | 450 | 124 | 75/90 | 49/90 |
| Adaptive | 6/90 (6.67%) | 0.0667 | 90/90 | 450 | 116 | 10/90 | 6/90 |
| Coverage-first adaptive | 35/90 (38.89%) | 0.4000 | 90/90 | 450 | 124 | 60/90 | 37/90 |

Both adaptive policies changed the query set in 89/90 incident–seed pairs relative to fixed. Greedy adaptive revisited early positive services frequently and used its budget on at most two services in 42 pairs. Reserving up to four of five calls for distinct services improved access to culprit evidence, but fixed still had the highest Top-1 and remains the default. All three policies used zero model tokens.

## Matched local model interpretation

Qwen 3.5 9B via local Ollama interpreted the fixed policy's saved evidence for seed 4101. Both modes received the same acquisition ledger. Hybrid also received the detector ranking and could cite only positive evidence. Deterministic fixed and hybrid each achieved 10/18 Top-1. LLM-only scored 4/18, abstained 13 times, and returned one rejected citation. Hybrid returned a supported candidate in all 18 cases. Model usage was 18,286 tokens and 93.5 summed interpretation seconds for hybrid, and 16,849 tokens and 86.0 seconds for LLM-only. A supported citation verifies the source of a claim. It can still support an incorrect candidate.

## Reproduce

```sh
uv run --extra lab python benchmarks/re2_ob_agent.py predict \
  --bundles "$RE2_OB_BUNDLES" --cases benchmarks/re2_ob_dev_ids.json \
  --output ./agent-dev --jobs 4

uv run python benchmarks/re2_ob_agent.py score \
  --predictions ./agent-dev/predictions.json --labels "$RE2_OB_LABELS" \
  --output ./agent-dev/results.json

uv run --extra lab --extra agent python benchmarks/re2_ob_reasoning.py predict \
  --predictions ./agent-dev/predictions.json --model qwen3.5:9b \
  --output ./agent-dev/model-predictions.jsonl

uv run python benchmarks/re2_ob_reasoning.py score \
  --predictions ./agent-dev/model-predictions.jsonl --cases benchmarks/re2_ob_dev_ids.json \
  --labels "$RE2_OB_LABELS" --output ./agent-dev/model-results.json
```
