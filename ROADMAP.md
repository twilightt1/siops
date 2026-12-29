# Roadmap

The project target was a verified public alpha by **February 5, 2027**. The
first public alpha series is live on GitHub. See the
[verification record](PROGRESS.md) for the checks and scope of `v0.1.0a41`.

| Priority | Delivery |
| --- | --- |
| P0 | Maintain the SDK, typed telemetry, replay, deterministic RCA, evidence-led investigation, reproducible evaluation, and source and wheel checks. |
| P1 | Strengthen matched-policy baselines and selective evaluation, keep the local OpenTelemetry walkthrough reproducible, and improve the extension and release experience. |
| P2 | Consider learned temporal or graph models, additional benchmarks, and workflow integrations once evaluation establishes a concrete need. |

## Release gates

- Exercise the clean install, synthetic offline benchmark, and a run from the
  pinned public RCAEval data.
- Check artifact verification, seeded degradation, and old score report format
  compatibility.
- Record the isolated live capture and replay outcome, or document the exact lab
  blocker for that release.
- Verify both supported Python versions, review release assets, and obtain
  authorization before publishing.

## Research gates

Lock the scheduler, reference baselines, resource envelope, and primary effect
before opening a fresh cohort. Prioritize a paired evaluation across incident
groups from another application and a train-only frequency baseline. Use
retrieval diagnostics and a scorer-only counterfactual to identify where an
extra query helps or displaces useful evidence. Claim a method improvement only
when the result transfers under equivalent input access. [Research protocol](RESEARCH.md)
