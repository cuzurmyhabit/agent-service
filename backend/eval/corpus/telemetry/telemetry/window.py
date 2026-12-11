"""Fixed time windows aligned to the epoch."""


def bucket_start(ts: int, size: int) -> int:
    return ts - ts % size


def group_counts(timestamps: list[int], size: int) -> dict[int, int]:
    out: dict[int, int] = {}
    for ts in timestamps:
        k = bucket_start(ts, size)
        out[k] = out.get(k, 0) + 1
    return out
