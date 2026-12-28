# Offline RCA on RE2-OnlineBoutique

The frozen RFC-0001 test split contains 18 incidents in six injected service–fault groups. The prediction process receives only the [opaque case IDs](re2_ob_test_ids.json) and public Incident Bundles. The scorer joins evaluator labels after the predictions have been written. It uses the service scorer from RCAEval commit `3c3e25f3f50a511beb777117b63ead4acb8fdf5a` and reports MRR from the same service rankings.

| Detector and ranker | Top-1 | Top-3 | Avg@5 | MRR |
| --- | --- | --- | --- | --- |
| BARO | 4/18 (22.22%) | 94.44% | 0.8111 | 0.5880 |
| Robust + anomaly | 14/18 (77.78%) | 100.00% | 0.9333 | 0.8704 |
| Robust + temporal | 14/18 (77.78%) | 100.00% | 0.9444 | 0.8796 |
| Robust + graph | 14/18 (77.78%) | 94.44% | 0.9111 | 0.8630 |
| Isolation Forest + anomaly | 7/18 (38.89%) | 72.22% | 0.7000 | 0.5820 |
| Isolation Forest + temporal | 7/18 (38.89%) | 77.78% | 0.7333 | 0.6056 |
| Isolation Forest + graph | 13/18 (72.22%) | 83.33% | 0.8333 | 0.8089 |

SIOps used 600 seconds on either side of the benchmark event marker and no telemetry masking. All 18 rankings were nonempty for each method. The metric limit did not truncate any case. The graph uses the first 20,000 incident spans available in the bundle's source order, and every test case reached that limit. BARO uses saved upstream rankings from the original RCAEval metrics input. The methods share case IDs and the service scorer, with different telemetry windows and inputs.

Graph propagation raised Isolation Forest Top-1 from 7 to 13 correct cases. Robust Top-1 stayed at 14 across rankers. These results apply to this test split. The fixture size and single system limit evidence of cross-system benefit.

## Reproduce

Use the normalized bundles and separate evaluator index from [RE2-OB input preparation](re2_ob_robustness.md#reproduce). Run the scoring command in an environment that can import the pinned RCAEval checkout, with the saved BARO result directory containing its per-case JSON files. Follow the [upstream setup](https://github.com/phamquiluan/RCAEval/blob/3c3e25f3f50a511beb777117b63ead4acb8fdf5a/docs/SETUP.md) and run BARO on the RE2-OB metrics archive with `python main.py --method baro --dataset re2-ob --length 20` from that checkout.

```sh
uv sync --locked --extra lab --python 3.12
uv run --no-sync python benchmarks/re2_ob_rca.py predict \
  --bundles "$RE2_OB_BUNDLES" --cases benchmarks/re2_ob_test_ids.json \
  --output predictions.json --jobs 4

PYTHONPATH="$RCAEVAL_CHECKOUT" python benchmarks/re2_ob_rca.py score \
  --predictions predictions.json --labels "$RE2_OB_LABELS" \
  --baro "$BARO_RESULTS" --output results.json
```
