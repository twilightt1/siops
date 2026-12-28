"""Use a project-specific ranker with the installed SIOps SDK."""

import argparse
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path

from siops.rca import RCAEngine
from siops.rca.rankers import Dependency
from siops.telemetry import ServiceId, TimeWindow
from siops.telemetry.replay import ReplayReader


class DownstreamRanker:
    """Give observed downstream services a small boost from anomalous callers."""

    name = "downstream-example"

    def score(
        self,
        anomalies: Mapping[ServiceId, float],
        dependencies: Sequence[Dependency],
        *,
        onsets: Mapping[ServiceId, datetime] | None = None,
    ) -> dict[ServiceId, float]:
        downstream = {
            edge.callee for edge in dependencies if anomalies.get(edge.caller, 0) > 0
        }
        return {
            service: score * 1.25 if service in downstream else score
            for service, score in anomalies.items()
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()

    reader = ReplayReader.from_bundle(args.bundle)
    start = reader.incident.observation_start
    end = reader.incident.observation_end
    midpoint = start + (end - start) / 2
    result = RCAEngine(ranker=DownstreamRanker()).investigate(
        reader,
        reference=TimeWindow(start=start, end=midpoint),
        incident=TimeWindow(start=midpoint, end=end),
    )
    print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
