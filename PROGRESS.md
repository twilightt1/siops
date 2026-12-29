# Progress

## December 29, 2026

The public alpha `v0.1.0a40` is available as a GitHub wheel and source
distribution. Its artifacts matched the published hashes. A clean macOS
Python 3.12 install reproduced the demo evidence, incident report, and
offline benchmark. The hosted checks below passed for commit `3328f59`.
[Public alpha](https://github.com/twilightt1/siops/releases/tag/v0.1.0a40) ·
[Hosted CI](https://github.com/twilightt1/siops/actions/runs/52485484221) ·
[Hosted release smoke](https://github.com/twilightt1/siops/actions/runs/52485484290)

SIOps `0.1.0a41` was prepared from that commit. It adds benchmark evidence
verification, Top-3 and Top-5 scores, and matched-access research comparisons.
[Changelog](CHANGELOG.md) · [Release](https://github.com/twilightt1/siops/releases/tag/v0.1.0a41)

| Gate | Local release verification |
| --- | --- |
| Package and CI | Ruff and strict mypy passed. Python 3.11.16 and 3.12.14 passed **133 tests each** with the 90-case local RCAEval snapshot enabled. The wheel and source distribution passed the CI package file checks. |
| Clean install | The wheel installed with the telemetry extra in separate Python 3.11 and 3.12 environments. Each reproduced the synthetic report, five saved alert queries, and both benchmark policies under two conditions, with 20 verified query artifacts. |
| Dependency review | `uv audit --locked` found no known vulnerabilities or adverse package statuses in 68 packages for each target Python version. |
| Public RCAEval workflow | The downloader fetched and verified one case from revision `8b6c06a7a15bcecdbf70b611a13b789c5925dc17`. Preparation, prediction, artifact verification, scoring, and report rendering completed. The 18-case study verified 3,240 query artifacts. |
| Live alert and replay | The installed candidate detected the isolated Cart fault in **1.81 seconds**, ranked `cart` first, exported the incident, verified the five artifacts, and replayed the same five queries after shutting down the fixture. Independent scoring used the full recorded Cart service identity. |
| Extension and governance | The repository includes SDK ranker and scheduler examples, an architecture guide, contribution and security instructions, and citation metadata validated against CFF 1.2.0. |

The Cart check is a single isolated application fixture. See
[the crossover study](benchmarks/otel_demo_crossover.md) for detection
results across sustained episodes and controls. See [evaluation](EVALUATION.md)
for the matched-policy results and how to reproduce them.

The GitHub repository name and release are established. PyPI returned HTTP 404
for the normalized public name `siops` on this date. Registry acceptance and
name reservation are pending. [PyPI name endpoint](https://pypi.org/simple/siops/)

## Remaining research and deployment work

- Freeze and evaluate the next acquisition policy on an application unseen
  during tuning. Include an incident-conditioned static baseline, graph-informed
  fixed workflow, and paired evidence costs. The current model comparison
  measures interpretation over a shared acquisition ledger.
- Report causal support separately from artifact integrity in a corpus with
  independently assigned evidence labels or propagation paths.
- Configure collector-side redaction for sensitive streams. Use
  `--strip-content` on capture when exporting content-stripped query evidence.
  A synchronous reader must implement its own I/O cancellation to terminate an
  in-flight read at the deadline. [Security](SECURITY.md) · [Architecture](docs/architecture.md)
