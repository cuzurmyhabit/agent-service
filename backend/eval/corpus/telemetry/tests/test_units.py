from telemetry.units import bytes_to_human


def test_binary_units():
    assert bytes_to_human(512) == "512 B"
    assert bytes_to_human(1000) == "1000 B"
    assert bytes_to_human(1536) == "1.5 KiB"
    assert bytes_to_human(1024 * 1024) == "1.0 MiB"
