from telemetry.format import format_duration


def test_format_duration():
    assert format_duration(850) == "850ms"
    assert format_duration(65_000) == "1m 05s"
    assert format_duration(600_000) == "10m 00s"
