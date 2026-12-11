"""Exponential retry backoff with a cap (docs/runtime.md)."""


def backoff_delays(base: float, factor: float, attempts: int, cap: float) -> list[float]:
    return [min(cap, base * factor**i) for i in range(attempts)]
