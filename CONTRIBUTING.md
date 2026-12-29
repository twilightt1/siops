# Contribute to SIOps

See the [code of conduct](CODE_OF_CONDUCT.md) for project discussions and the [roadmap](ROADMAP.md) for current priorities.

## Report a reproducible problem

Start with the [installed quickstart](README.md#install-the-alpha) if the problem is with installation or the CLI. The offline demo generates a small incident you can use in a public report. Run the following commands in a directory where the output paths are new.

```sh
python --version
siops --version
siops demo ./siops-demo
siops unpack ./siops-demo/incident.zip ./received
siops verify ./received
siops replay ./received alert-0001 ./replayed
```

A successful verification reports five verified queries. The replay returns `matched` and ranks `inventory` first. If a step fails, stop at the first failure and include its error output in a [reproduction report](https://github.com/twilightt1/siops/issues/new?template=reproduction.yml). Include your OS, architecture, install command, exact failing command, and expected result.

The OpenTelemetry replay CI job generates its own demo inputs. After
`uv sync --locked --extra telemetry`, reproduce the check with
`uv run --no-sync pytest -q tests/contract/test_replay_pipeline.py`.
It tests alert thresholds, archive replay and benchmark scoring without
downloading release fixtures.

Use synthetic inputs or a public case ID. Leave private telemetry, credentials, evaluator labels, and research artifacts outside the issue and any pull request.

For suspected security problems, use the private reporting channel described in the [security policy](SECURITY.md).

## Prepare a change

Fork and clone the repository. [Install uv](https://docs.astral.sh/uv/getting-started/installation/) and run the checks from the repository root.

```sh
uv sync --locked --extra lab --extra agent --python 3.12
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src tests examples/custom_ranker.py examples/custom_scheduler.py
uv run --no-sync pytest
```

The public test suite uses synthetic inputs by default. Tests that require a local RCAEval snapshot are skipped when the data paths are unset. The [CI workflow](https://github.com/twilightt1/siops/blob/main/.github/workflows/ci.yml) checks Python 3.11 and 3.12 and smoke-tests the wheel. For changes to packaging, also run `uv build --python 3.12` and install the new wheel in a separate environment before testing the CLI.

Use the [developer guide](docs/developer-guide.md) for extension points and runnable SDK examples. In your pull request, explain the user-facing change and include the commands you ran and their results.
