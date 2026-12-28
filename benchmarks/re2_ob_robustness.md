# RE2-OB telemetry robustness

The [manifest](re2_ob_robustness_manifest.json) fixes 90 cases, their existing grouped splits, and nine conditions before scoring. Each incident and condition has a paired five-query investigation with fixed selection and coverage-first adaptive selection. Both use the same 120-second observation window, 30-second deadline and deterministic ranker. Global signal removal and per-service × signal masks use the same reader contract. Predictions and content-addressed evidence are written before the scorer loads evaluator labels.

## Held-out results

The test split contains 18 incidents in six service × fault groups. The 90 rows at 30% are five masks per incident. The interval resamples the six groups with replacement and is descriptive given the small number of independent groups.

| Telemetry | Pairs | Fixed Top-1 | Fixed MRR | Coverage-first Top-1 | Coverage-first MRR | Top-1 change, 95% interval |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Full | 18 | 8/18 | .4722 | 5/18 | .3056 | −16.67 pp [−50.00, 0.00] |
| 30% mask | 90 | 24/90 | .2833 | 14/90 | .1722 | −11.11 pp [−33.33, 0.00] |
| 60% mask | 18 | 2/18 | .1389 | 2/18 | .1389 | 0.00 pp [0.00, 0.00] |
| Logs removed | 18 | 8/18 | .4722 | 5/18 | .3056 | −16.67 pp [−50.00, 0.00] |
| Traces removed | 18 | 8/18 | .4722 | 5/18 | .3056 | −16.67 pp [−50.00, 0.00] |

At 30% mask, fixed missed the culprit in 45/90 acquisitions and coverage-first missed it in 60/90. The culprit was queried without usable data in another 18 and 13 pairs, respectively. Only three pairs per method ranked the culprit below first. This points to evidence acquisition as the main failure mode at five queries. Both methods returned five tool responses per pair at zero model tokens. Fixed had 135 unavailable responses out of 450 and coverage-first had 140. On the local four-worker run their median/P95 investigation times were 73/101 ms and 65/90 ms, respectively. These timings exclude loading the replay bundle.

Under 30% masking, both policies emit a ranking in every pair. At the prespecified score-gap threshold 0.50, fixed emits in 40.0% of pairs with 50.0% error among emitted rankings. Coverage-first emits in 27.8% with 60.0% error. The score gap is a diagnostic and has no probability calibration. At 60% masking both emit a ranking in 17/18 pairs.

Unchanged scores after complete log or trace removal describe these schedules and this budget. They do not establish that the signals lack diagnostic value. The 90-case aggregate includes training and development incidents and is descriptive. At 30% masking it was 175/450 (.4048 MRR) for fixed and 115/450 (.2611 MRR) for coverage-first.

## Matched model interpretation

For all 18 held-out incidents, the same fixed acquisition ledger for each condition was interpreted by local Qwen 3.5 9B through the two modes. The 30% comparison uses the predeclared seed 4101. Each mode used the remainder of the 30-second deadline after telemetry acquisition. Latencies below are summed interpretation seconds across the 18 pairs.

| Telemetry | Method | Top-1 | Accepted outputs | Model tokens | Interpretation |
| --- | --- | ---: | ---: | ---: | ---: |
| Full | Fixed | 8/18 | 18/18 | 0 | — |
| Full | LLM-only | 3/18 | 4/18 | 21,900 | 104.4 s |
| Full | Hybrid | 8/18 | 18/18 | 23,818 | 115.4 s |
| 30%, seed 4101 | Fixed | 4/18 | 18/18 | 0 | — |
| 30%, seed 4101 | LLM-only | 2/18 | 3/18 | 14,624 | 73.7 s |
| 30%, seed 4101 | Hybrid | 4/18 | 14/18 | 15,868 | 80.4 s |

Hybrid matched fixed Top-1 in both conditions and provided citation-checked responses at an additional compute cost. Under masking, its 14 accepted outputs included four correct diagnoses and ten errors. LLM-only abstained more often, with 14 abstentions at full telemetry and 15 under masking. This comparison measures interpretation with a shared query ledger. It does not evaluate model-selected queries or validate generalization to other applications.

## Reproduce

Prepare the inputs once from the [pinned RCAEval Parquet snapshot](https://huggingface.co/datasets/phamquiluan/RCAEval/tree/8b6c06a7a15bcecdbf70b611a13b789c5925dc17). The preparation script recreates opaque case IDs and validates their split against the manifest. Keep the source tree and evaluator index outside the predictor's input directory.

```sh
siops_data="$HOME/.cache/siops/re2-ob"
uvx --from huggingface-hub hf download phamquiluan/RCAEval --repo-type dataset \
  --revision 8b6c06a7a15bcecdbf70b611a13b789c5925dc17 \
  --include 're2ob_*/*' --local-dir "$siops_data/source"
uv run --extra lab python benchmarks/prepare_re2_ob.py \
  --source "$siops_data/source" --output "$siops_data/prepared"
export RE2_OB_BUNDLES="$siops_data/prepared/bundles"
export RE2_OB_LABELS="$siops_data/prepared/evaluator/labels.json"

uv run --extra lab python benchmarks/re2_ob_robustness.py predict \
  --manifest benchmarks/re2_ob_robustness_manifest.json \
  --bundles "$RE2_OB_BUNDLES" --output ./robustness --jobs 4

uv run python benchmarks/re2_ob_robustness.py score \
  --manifest benchmarks/re2_ob_robustness_manifest.json \
  --predictions ./robustness/predictions.json --labels "$RE2_OB_LABELS" \
  --output ./robustness/results.json

uv run --extra lab --extra agent python benchmarks/re2_ob_reasoning.py predict \
  --manifest benchmarks/re2_ob_robustness_manifest.json --regime mask30 \
  --predictions ./robustness/predictions.json --timeout 30 \
  --model qwen3.5:9b --output ./robustness/model-mask30.jsonl

uv run python benchmarks/re2_ob_reasoning.py score \
  --manifest benchmarks/re2_ob_robustness_manifest.json \
  --predictions ./robustness/model-mask30.jsonl --labels "$RE2_OB_LABELS" \
  --output ./robustness/model-mask30-results.json
```

The complete-telemetry [offline RCA report](re2_ob_offline_rca.md) contains the independent BARO comparison on the same held-out cohort, along with its observation and access protocol. Its access protocol differs from the five-query comparison above.
