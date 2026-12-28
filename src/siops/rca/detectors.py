"""Comparable statistical and model-based anomaly detectors."""

import json
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from math import log1p
from statistics import quantiles
from typing import Protocol

from siops.telemetry import MetricPoint

Series = tuple[str, str | None, str]


@dataclass(frozen=True)
class MetricShift:
    name: str
    unit: str | None
    reference_samples: int
    incident_samples: int
    reference_median: float
    incident_median: float
    score: float
    onset: datetime | None


@dataclass(frozen=True)
class Anomaly:
    score: float
    shifts: tuple[MetricShift, ...]


class Detector(Protocol):
    name: str

    def score(
        self, reference: Sequence[MetricPoint], incident: Sequence[MetricPoint]
    ) -> Anomaly | None: ...


def _series(
    points: Sequence[MetricPoint], *, preserve_attributes: bool = False
) -> dict[Series, dict[datetime, float]]:
    values: dict[Series, dict[datetime, float]] = defaultdict(dict)
    for point in points:
        attributes = (
            json.dumps(point.attributes, sort_keys=True, separators=(",", ":"))
            if preserve_attributes
            else ""
        )
        values[point.name, point.unit, attributes][point.timestamp] = point.value
    return dict(values)


def _shift(
    reference: Sequence[float], incident: Sequence[float]
) -> tuple[float, float, float, float]:
    q = quantiles(reference, n=20, method="inclusive")
    r = quantiles(incident, n=20, method="inclusive")
    scale = max(q[14] - q[4], 0.05 * max(abs(q[9]), abs(q[17])), 1e-9)
    return q[9], r[9], log1p(max(abs(r[9] - q[9]), abs(r[17] - q[17])) / scale), scale


def _onset(
    series: dict[datetime, float], center: float, scale: float
) -> datetime | None:
    start = None
    run = 0
    for stamp, value in sorted(series.items()):
        if abs(value - center) > 3 * scale:
            if not run:
                start = stamp
            run += 1
            if run == 3:
                return start
        else:
            run = 0
    return None


def _metric_shifts(
    reference: dict[Series, dict[datetime, float]],
    incident: dict[Series, dict[datetime, float]],
) -> tuple[MetricShift, ...]:
    shifts = []
    shared = reference.keys() & incident.keys()
    for key in sorted(shared, key=lambda item: (item[0], item[1] or "", item[2])):
        name, unit, _ = key
        a, b = reference[key], incident[key]
        if min(len(a), len(b)) >= 3:
            before, during, strength, scale = _shift(list(a.values()), list(b.values()))
            shifts.append(
                MetricShift(
                    name,
                    unit,
                    len(a),
                    len(b),
                    before,
                    during,
                    strength,
                    _onset(b, before, scale),
                )
            )
    return tuple(
        sorted(shifts, key=lambda item: (-item.score, item.name, item.unit or ""))
    )


class RobustDetector:
    name = "robust"

    def __init__(self, *, preserve_attributes: bool = False) -> None:
        self.preserve_attributes = preserve_attributes

    def score(
        self, reference: Sequence[MetricPoint], incident: Sequence[MetricPoint]
    ) -> Anomaly | None:
        shifts = _metric_shifts(
            _series(reference, preserve_attributes=self.preserve_attributes),
            _series(incident, preserve_attributes=self.preserve_attributes),
        )
        return Anomaly(shifts[0].score, shifts) if shifts else None


def _vectors(
    data: dict[Series, dict[datetime, float]], keys: Sequence[Series]
) -> list[list[float]]:
    timestamps = set(data[keys[0]])
    for key in keys[1:]:
        timestamps.intersection_update(data[key])
    return [[data[key][stamp] for key in keys] for stamp in sorted(timestamps)]


class IsolationForestDetector:
    name = "isolation-forest"

    def __init__(self, seed: int = 4101) -> None:
        self.seed = seed

    def score(
        self, reference: Sequence[MetricPoint], incident: Sequence[MetricPoint]
    ) -> Anomaly | None:
        from sklearn.ensemble import IsolationForest  # type: ignore[import-untyped]

        before, during = _series(reference), _series(incident)
        shifts = _metric_shifts(before, during)
        if not shifts:
            return None
        keys = sorted(
            ((row.name, row.unit, "") for row in shifts),
            key=lambda key: (key[0], key[1] or ""),
        )
        train, test = _vectors(before, keys), _vectors(during, keys)
        if min(len(train), len(test)) < 8:
            return None
        model = IsolationForest(
            n_estimators=32,
            max_samples=min(128, len(train)),
            random_state=self.seed,
            n_jobs=1,
        )
        model.fit(train)
        normal = [-float(value) for value in model.score_samples(train)]
        abnormal = [-float(value) for value in model.score_samples(test)]
        q = quantiles(normal, n=20, method="inclusive")
        r = quantiles(abnormal, n=20, method="inclusive")
        scale = max(q[14] - q[4], 0.05 * abs(q[9]), 1e-9)
        score = log1p(max(0.0, r[9] - q[9], r[17] - q[17]) / scale)
        return Anomaly(score, shifts)
