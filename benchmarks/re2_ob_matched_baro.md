# RE2-OnlineBoutique matched-metric BARO comparison

## Protocol

Use the [18 frozen test cases](re2_ob_test_ids.json) and the normalized
RCAEval bundles from the [pinned source snapshot](re2_ob_robustness.md#reproduce).
The published BARO metric ranker and SIOps robust anomaly and temporal
ranking receive the same metrics. Each case uses 60 seconds before and after
the benchmark event marker. This is known-incident localization. The marker
is supplied to all three methods, and the comparison runs BARO's ranking
stage directly from the [pinned RCAEval implementation](https://github.com/phamquiluan/RCAEval/blob/3c3e25f3f50a511beb777117b63ead4acb8fdf5a/RCAEval/e2e/baro.py).

The predictor reads two metric windows per service with 12,000 records
allowed per request. It makes a wide metric table and keeps timestamps with
values for every series so both systems receive exactly the same samples.
One incomplete timestamp was dropped in one case before scoring. The
remaining input contained 156,530 metric records across 18 cases. The metric
queries were untruncated. Logs and traces are outside this comparison.

The predictor saves method rankings, observation windows, runtime versions,
and normalized bundle hashes. A separate scorer opens evaluator labels and
uses RCAEval's service-rank deduplication and AC@k. Apply the same service
mapping to all methods.

## Results

| Method | AC@1 | AC@3 | AC@5 | MRR |
| --- | ---: | ---: | ---: | ---: |
| BARO | 13/18 (72.2%) | 18/18 | 18/18 | .8611 |
| SIOps robust anomaly | 11/18 (61.1%) | 18/18 | 18/18 | .7778 |
| SIOps robust temporal | 10/18 (55.6%) | 18/18 | 18/18 | .7685 |

BARO alone was correct at rank 1 in five pairs against robust anomaly, and
robust anomaly alone in three. Against robust temporal the counts were
six and three. The [historical comparison](re2_ob_offline_rca.md) reported
4/18 for BARO and 14/18 for robust temporal under different input windows.
The ordering changes when the methods share the short metric input. This
cohort has six service–fault groups, which limits comparative claims. The experiment's scope is offline snapshot ranking with full access to the aligned metrics.

## Reproduce

Set `RCAEVAL_CHECKOUT` to a clean checkout of the pinned RCAEval commit.
Prepare the public bundles and evaluator index with the
[RE2-OB recipe](re2_ob_robustness.md#reproduce). The separate commands below
use the same source environment. The extra analysis dependencies are used
only by the benchmark and the upstream scorer.

```sh
uv sync --locked --extra lab --python 3.12
uv run --no-sync --python 3.12 --with pandas==3.1.2 \
  --with requests==2.34.2 --with tqdm==4.70.2 --with networkx==3.7 \
  python benchmarks/re2_ob_matched_baro.py --rcaeval "$RCAEVAL_CHECKOUT" \
  predict "$RE2_OB_BUNDLES" ./matched-baro-predictions.json
uv run --no-sync --python 3.12 --with pandas==3.1.2 \
  --with requests==2.34.2 --with tqdm==4.70.2 --with networkx==3.7 \
  python benchmarks/re2_ob_matched_baro.py --rcaeval "$RCAEVAL_CHECKOUT" \
  score ./matched-baro-predictions.json "$RE2_OB_LABELS" ./matched-baro-scores.json
```
