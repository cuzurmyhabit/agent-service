"""Event validation (docs/format.md): required keys and types; booleans are not integers."""

REQUIRED = {"ts": int, "level": str, "latency_ms": int}


def _is_type(value, typ) -> bool:
    if typ is int:
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, typ)


def validate_event(event: dict) -> list[str]:
    errors = []
    for key, typ in REQUIRED.items():
        if key not in event:
            errors.append(f"missing {key}")
        elif not _is_type(event[key], typ):
            errors.append(f"bad type {key}")
    return errors
