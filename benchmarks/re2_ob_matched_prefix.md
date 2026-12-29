# RE2-OnlineBoutique matched fifth-query evaluation

## Protocol

This is a follow-up evaluation on the previously reported
[18-case RE2-OnlineBoutique test split](re2_ob_test_ids.json). The incidents
belong to six service–fault groups. The [manifest](re2_ob_matched_prefix.json)
was fixed before this run was scored. Both matched arms query metrics from
the same four services in the same order and use the same candidate scoring.
The fixed arm takes the next scheduled cell. The adaptive arm chooses the
fifth cell from the evidence seen so far. A third arm uses the standard fixed
policy without an explicit prefix.

Every run has five attempts, a 30-second investigation deadline, and a
60-second window before and after the benchmark event marker. Both masking
strategies request 30% of the service–modality cells with seeds 4101–4105.
A fourth condition simulates a 30-second arrival delay for metrics. The
prediction process used only normalized bundles for the opaque IDs. The
scoring process then paired the saved predictions within incident and seed and
resampled the six service–fault groups 10,000 times with seed 4101.

## Results

Top-k gives the fraction of pairs where the labelled culprit occurs in the
first k candidates. The two fixed arms had identical ranks and query evidence
in this run. All three arms emitted rankings in all conditions, so operational
Top-1 equals ranking Top-1 here.

| Condition | Pairs | Fixed Top-1 | Adaptive Top-1 | Fixed / adaptive Top-3 and Top-5 | Fixed / adaptive MRR | Adaptive Δ Top-1, 95% group bootstrap |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Full telemetry | 18 | 8/18 | 5/18 | 50.0% / 33.3% | .4722 / .3056 | −16.7 pp [−50.0, 0.0] |
| 30% cell mask | 90 | 24/90 | 14/90 | 30.0% / 18.9% | .2833 / .1722 | −11.1 pp [−33.3, 0.0] |
| 30% service-clustered mask | 90 | 26/90 | 16/90 | 33.3% / 22.2% | .3111 / .2000 | −11.1 pp [−33.3, 0.0] |
| Metrics delayed 30 seconds | 18 | 9/18 | 6/18 | 50.0% / 33.3% | .5000 / .3333 | −16.7 pp [−50.0, 0.0] |

The first four query results matched in all **216** paired rows, and the fifth
cell changed in all 216. Adaptation rescued zero first-place results and harmed
three full-telemetry pairs, ten cell-mask pairs, ten service-clustered pairs,
and three delayed pairs. In both masked conditions the fixed arm queried the
culprit in 45/90 pairs and the adaptive arm in 30/90. Under clustered masking,
the adaptive arm returned fewer unavailable responses, 101/450 versus
132/450, while receiving fewer successful culprit responses, 20/90 versus
30/90. A successful response here means an on-time `ok` query for the
labelled service. The response can still carry weak or truncated evidence.

The run checked **3,240** saved query artifacts across 648 predictions. Each arm
used five calls per pair, with zero model tokens and no late or errored calls.
The median investigation wall time ranged from 63 to 95 ms across the 12
arm–condition summaries on macOS arm64 with Python 3.12.14. Timing excludes
input preparation and independent scoring. Evidence verification confirms
that saved responses and citations agree with the ledger. Causal correctness
was scored separately against benchmark labels.

These masks repeat the same incidents. The intervals are descriptive with
six independent groups. The comparison supports a narrow finding about this
follow-up policy and cohort. A fresh application and a stronger
incident-conditioned static baseline are needed for a method claim.

## Reproduce

Prepare the 90 opaque bundles and legacy evaluator index from the pinned
snapshot using [the existing RE2-OB recipe](re2_ob_robustness.md#reproduce).
From the candidate source checkout, set `RE2_OB_BUNDLES` and `RE2_OB_LABELS`
as in that recipe and use new output paths.

```sh
uv sync --locked --extra telemetry --python 3.12
uv run --no-sync siops benchmark predict benchmarks/re2_ob_matched_prefix.json \
  "$RE2_OB_BUNDLES" ./matched-prefix
uv run --no-sync siops benchmark verify ./matched-prefix > verified.json
uv run --no-sync python benchmarks/score_re2_ob_matched_prefix.py \
  ./matched-prefix/predictions.json "$RE2_OB_LABELS" ./matched-prefix-evaluation
uv run --no-sync siops benchmark report ./matched-prefix-evaluation/scores.json \
  ./matched-prefix-evaluation/report.html
```

The prediction ledger carries bundle fingerprints, runtime version, and every
query reference. The scorer emits `scores.json` and `acquisition.json`. Keep
the evaluator index separate until prediction and verification finish.
