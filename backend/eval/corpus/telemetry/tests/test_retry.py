from telemetry.retry import backoff_delays


def test_backoff_is_capped():
    assert backoff_delays(1, 2, 5, 5) == [1, 2, 4, 5, 5]
