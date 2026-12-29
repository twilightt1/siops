# Architecture

SIOps is a library-first toolkit with two entry points. The offline path starts
from a versioned Incident Bundle. The live path starts from probe outcomes and
local OpenTelemetry Collector exports. Both use the same typed telemetry
requests and bounded investigator. [Data flow and module map](docs/architecture.md)

| Layer | Interface and responsibility |
| --- | --- |
| Telemetry | `TelemetryReader` exposes metrics, logs, traces, and service inventory with availability and truncation status. |
| Replay | `ReplayReader` queries Parquet through embedded DuckDB and applies time cutoffs, seeded masks, signal removal, and simulated delays. |
| RCA | `RCAEngine` composes replaceable detectors and rankers. Trace parent links provide service dependency edges for the graph ranker. |
| Investigation | `Investigator` uses query budgets and read-only tools to collect evidence. Optional local model reasoning interprets a compact representation of the observed results. |
| Evaluation | `siops benchmark predict` writes a label-free ledger. `siops benchmark score` joins it with evaluator labels. `siops benchmark verify` checks the saved query artifacts. |
| Developer interface | The SDK and `siops` CLI expose readers, detectors, rankers, query schedulers, and reporting. |

[SDK contracts and plugin examples](docs/developer-guide.md) · [Design decisions](DECISIONS.md) · [Security policy](SECURITY.md)
