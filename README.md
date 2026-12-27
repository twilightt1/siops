# SentinelOps AI

SentinelOps AI is a Python project for root cause analysis of microservice incidents. The initial package provides an installable command-line entry point and a development workflow for Python 3.11 and 3.12.

## Quick start

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run these commands from the repository root.

```sh
uv sync --locked --python 3.12
uv run --no-sync sentinelops --version
```

## Development checks

```sh
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy
uv run --no-sync pytest
uv audit --locked --python-version 3.12
uv build --python 3.12
```

GitHub Actions runs these checks on Python 3.11 and 3.12. The source distribution includes the package and its smoke tests. Benchmark inputs and experiment recordings stay in the research workspace.

SentinelOps AI is available under the [Apache License, Version 2.0](LICENSE).
