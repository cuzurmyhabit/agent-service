"""Latency statistics. Percentiles use the nearest-rank method (docs/alerts.md)."""

import math


def percentile(values: list[int], p: float) -> int:
    if not values:
        raise ValueError("no values")
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return ordered[rank - 1]


def mean(values: list[int]) -> float:
    return sum(values) / len(values)
