from telemetry.validate import validate_event


def test_valid_event():
    assert validate_event({"ts": 1, "level": "info", "latency_ms": 3}) == []


def test_bool_is_not_an_int():
    assert validate_event({"ts": 1, "level": "info", "latency_ms": True}) == ["bad type latency_ms"]
    assert validate_event({"level": "info", "latency_ms": 3}) == ["missing ts"]
