from telemetry.parse import parse_line


def test_parse_basic_line():
    d = parse_line("2026-03-01T10:00:00Z level=info latency_ms=12 path=/x")
    assert d == {"ts": 1772359200, "level": "info", "latency_ms": 12, "path": "/x"}


def test_value_may_contain_equals():
    d = parse_line("2026-03-01T10:00:00Z level=warn latency_ms=7 path=/search?q=a=b")
    assert d["path"] == "/search?q=a=b"
