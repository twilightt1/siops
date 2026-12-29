# Working on SIOps

Read [PROGRESS.md](PROGRESS.md), [ROADMAP.md](ROADMAP.md), and
[EVALUATION.md](EVALUATION.md) before choosing the next task. Review the current
Git state and preserve in-progress work in the shared checkout.

- Keep the SDK and CLI compatible with the documented telemetry, evidence, and
  replay contracts. Exercise both entry points when a change crosses them.
- Keep benchmark labels, answer-bearing source names, and test-tuned settings
  outside the predictor. Freeze splits, inputs, windows, masks, and budgets
  before inspecting scores.
- Use read-only telemetry tools and isolated local fixtures for fault
  injection. Follow the [security policy](SECURITY.md) for sharing artifacts.
- Run the relevant checks on Python 3.11 and 3.12. Record the commands and
  actual outcomes in [PROGRESS.md](PROGRESS.md). [Developer setup](CONTRIBUTING.md)
- Obtain authorization before publishing a release, uploading telemetry, or
  exposing repository content beyond its current access policy.
