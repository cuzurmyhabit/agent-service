"""Duration formatting (docs/format.md)."""


def format_duration(ms: int) -> str:
    if ms < 1000:
        return f"{ms}ms"
    total_s = ms // 1000
    m, s = divmod(total_s, 60)
    return f"{m}m {s:02d}s"
