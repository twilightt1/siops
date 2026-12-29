# Security policy

## Report privately

Use the [private vulnerability report form](https://github.com/twilightt1/siops/security/advisories/new) for suspected security problems in SIOps. Keep details and attachments in that report while maintainers assess the issue. Use the [reproduction form](https://github.com/twilightt1/siops/issues/new?template=reproduction.yml) for ordinary installation and usage bugs.

Include the SIOps version or commit, Python version, operating system, affected feature, and observed impact. Check the [latest published alpha](https://github.com/twilightt1/siops/releases) when practical. Use synthetic inputs to illustrate the issue and remove credentials, private telemetry, and evaluator data from attachments.

## Handling live telemetry

Use `--strip-content` with capture, triage, or watch when the normalized bundle and query evidence must exclude log bodies and free-form attributes. Apply the collector's redaction rules before writing its local exports. The optional model workflow sends compact comparison records to a model endpoint on loopback. [Content handling](README.md#strip-content-during-capture-and-investigation)

## Handling incident archives

Incident ZIPs can retain metric names and values, service identities, timestamps, and trace identifiers even after content stripping. [Review the retained fields](README.md#export-and-replay-on-another-machine) before sharing an archive.

Use ZIPs from a sender you trust. File hashes and evidence checks establish that archive contents match the included manifest and ledger. Confirm the sender separately before opening shared artifacts. To view a received investigation using your installed SIOps renderer, unpack the archive and run the following command, then open the resulting HTML.

```sh
siops report ./received ./received-report.html
```
