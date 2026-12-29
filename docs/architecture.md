# SIOps architecture

SIOps turns probe failures and an OpenTelemetry Collector file export into a local incident report. The same telemetry contract lets the investigator work from saved Parquet files. An incident archive carries the inputs and evidence needed to inspect the investigation or replay it on another machine.

```mermaid
flowchart LR
    Probes["Probe outcomes (JSON Lines)"] --> Triage["Alert detection and triage"]
    OTLP["Collector export (OTLP JSON Lines)"] --> Triage
    Triage --> Bundle["Incident Bundle (Parquet)"]
    Triage --> Reader["TelemetryReader"]
    Reader --> Agent["Bounded investigation"]
    Agent --> Evidence["Query ledger and evidence"]
    Evidence --> Report["HTML report"]
    Bundle --> Archive["Incident ZIP"]
    Evidence --> Archive
    Report --> Archive
    Archive --> Unpack["Verify and unpack"]
    Unpack --> Replay["Offline replay"]
    Replay --> Reader
```

## From probes to a saved alert

| Stage | Where to start | Output |
| --- | --- | --- |
| Detect | [AlertDetector](../src/siops/alerts.py) and [watch loop](../src/siops/watch.py) | Alert and recovery events from consecutive probe outcomes |
| Capture | [TriageSession](../src/siops/triage.py) and [OTLPFileReader](../src/siops/adapters/otlp.py) | A bounded window with service inventory, metrics, logs, and traces |
| Investigate | [Investigator](../src/siops/agent/investigation.py) and [InvestigationTools](../src/siops/agent/tools.py) | Ranked candidates or abstention, plus the query ledger and evidence files |
| Report | [Report renderer](../src/siops/report.py) and [trace topology](../src/siops/report_topology.py) | Local HTML with the alert, candidate citations, and observed trace dependencies |
| Share and replay | [Export](../src/siops/export.py), [unpack](../src/siops/unpack.py), and [alert replay](../src/siops/triage_replay.py) | A verified snapshot and a comparison between saved and replayed investigations |

`siops watch` follows an appended probe file. `siops triage` walks a recorded probe stream. Both use the detected alert time to split the saved observation window into reference and incident windows. Start with [the offline demo](../README.md#install-the-alpha) to see the complete output without a running Collector.

## Reader and investigation contracts

- [TelemetryReader](../src/siops/telemetry/reader.py) accepts typed, service-scoped or cross-service requests. Its results distinguish available records, empty results, and unavailable signals. Queries use half-open UTC time windows and carry truncation separately from availability.
- [ReplayReader](../src/siops/telemetry/replay.py) uses DuckDB to read bundle files. The optional `as_of` bounds visibility by event time. Deterministic masks, dropped signals, and simulated delays create reader variants over the same files.
- [RCAEngine](../src/siops/rca/engine.py) performs snapshot RCA with replaceable detectors and rankers. `siops agent` instead runs the budgeted investigator, which can use a fixed or adaptive query policy.
- Investigation tools enforce service scope, time window, record limit, query count, and a deadline. A synchronous reader call can finish after the deadline. Its result is recorded as late and withheld from scoring.
- [EvidenceStore](../src/siops/agent/evidence.py) writes successful query responses with their request metadata. The ledger records each call and links responses by artifact ID. Candidate citations point back to those responses.

## What travels in the archive

| Path | Contents |
| --- | --- |
| `triage.json` | Alert windows, query ledger, ranking and saved replay settings when available |
| `alert-0001/bundle/` | Incident manifest, service inventory and available Parquet signals |
| `alert-0001/evidence/` | Saved query responses referenced by the ledger |
| `report.html` | Human-readable report that opens locally in a browser |
| `SHA256SUMS` | File hashes used when unpacking the archive |

`siops unpack` checks archive membership, hashes, evidence metadata, and candidate citations before publishing the output directory. `siops verify` repeats the evidence checks on an unpacked run. Treat archives as telemetry exports, since bundles can carry sensitive values. When sharing, [content stripping](developer-guide.md#content-stripped-triage-exports) removes log bodies and free-form attributes but preserves fields such as service names, timestamps, and metric values. Review the retained fields before distributing an archive.

`siops replay` uses the recorded deterministic settings and windows. It compares the query calls, candidates, and investigation summary and ignores elapsed time per call. Use a fresh output directory outside the saved run. When saved settings are absent, `siops agent` can start a new investigation from the bundle.

## Follow an incident on disk

Run these commands in a new directory with `siops[telemetry]` installed.

```sh
siops demo ./demo
siops unpack ./demo/incident.zip ./received
siops inspect ./received/alert-0001/bundle
siops verify ./received
siops replay ./received alert-0001 ./replay-evidence
```

For this synthetic fixture, verification reports five verified queries. Replay reports `matched` with `inventory` ranked first. Open `./received/report.html` to trace that candidate to its query evidence. The [developer guide](developer-guide.md) shows how to supply a reader, detector, ranker, or scheduler through the Python API.
