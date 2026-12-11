"""Parse one log line (docs/format.md)."""

from datetime import datetime


def parse_line(line: str) -> dict:
    ts_text, *pairs = line.split()
    out: dict = {"ts": int(datetime.fromisoformat(ts_text.replace("Z", "+00:00")).timestamp())}
    for pair in pairs:
        key, value = pair.split("=", 1)
        out[key] = value
    if "latency_ms" in out:
        out["latency_ms"] = int(out["latency_ms"])
    return out
