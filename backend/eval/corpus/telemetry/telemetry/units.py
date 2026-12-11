"""Human readable byte sizes in binary units (1 KiB = 1024 bytes)."""

UNITS = ["B", "KiB", "MiB", "GiB"]
STEP = 1024


def bytes_to_human(n: int) -> str:
    size = float(n)
    for unit in UNITS:
        if size < STEP or unit == UNITS[-1]:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= STEP
    raise AssertionError("unreachable")
