# Design decisions

## Library first and local execution

Python models and reader protocols are the integration boundary. Parquet
bundles and embedded DuckDB keep replay portable. The default ranker and
investigator run locally with deterministic policies. Isolation Forest and
LangGraph model reasoning are optional extras. The OpenTelemetry Collector
owns live telemetry collection. [Architecture](docs/architecture.md)

## Availability, time, and query cost

Use half-open UTC windows and keep empty, unavailable, truncated, and late
responses distinguishable. Inventory visibility remains independent of
telemetry masks. The investigator enforces service scope, record caps, and the
attempt budget. The deadline stops new reads and excludes late responses from
scoring. A reader implementation controls cancellation of its synchronous I/O.
[Reader and investigation contracts](docs/architecture.md#reader-and-investigation-contracts)

## Independent evaluation

Prepare opaque IDs and evaluator labels before replay. The predictor receives
the public bundles and a frozen manifest. Score the recorded predictions after
acquisition. Use shared case IDs, observation windows, masks, and budgets
within each matched comparison. Pair results within cases and report
uncertainty over independent groups. [Evaluation](EVALUATION.md)

## Evidence verification

Use the saved query response hash and the report's service, signal, window,
and availability as the verification boundary. Benchmarks and incident
archives apply the same candidate citation rules. Benchmark verification reads
the prediction ledger and evidence directory. Evaluator labels supply the
separate outcome check. [Benchmark workflow](README.md#benchmark-replay)

## Release artifacts

Use Apache-2.0 for SIOps source and retain upstream licensing for benchmark
data and dependencies. Publish only reviewed source, wheels, and approved
assets. Tag formats, software versions, and artifact schemas version
independently. Advance the alpha version for a new CLI or score format and keep
the report reader compatible with earlier score files. [Release history](CHANGELOG.md)
