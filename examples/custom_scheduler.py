"""Add a query scheduler to a benchmark using the installed SIOps SDK."""

import argparse
from pathlib import Path

from siops.agent.scheduling import QueryCell, SchedulingContext
from siops.benchmark import AgentArm, BenchmarkManifest
from siops.benchmark_replay import predict_benchmark
from siops.telemetry import Signal


class AlternateSignals:
    """Alternate metrics and logs while unasked cells of each type remain."""

    name = "alternate-signals"

    def choose(self, context: SchedulingContext) -> QueryCell | None:
        signal = (
            Signal.LOGS
            if context.calls and context.calls[-1].signal is Signal.METRICS
            else Signal.METRICS
        )
        return next(
            (cell for cell in context.remaining_cells if cell.signal is signal), None
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("bundles", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()

    manifest = BenchmarkManifest.model_validate_json(args.manifest.read_bytes())
    arm = AgentArm(
        name=AlternateSignals.name, mode="agent", scheduler=AlternateSignals.name
    )
    settings = manifest.model_dump(mode="json") | {"arms": [*manifest.arms, arm]}
    predict_benchmark(
        BenchmarkManifest.model_validate(settings),
        args.bundles,
        args.output,
        schedulers={AlternateSignals.name: AlternateSignals},
    )
    print(args.output / "predictions.json")


if __name__ == "__main__":
    main()
