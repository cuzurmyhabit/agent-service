from telemetry.alerts import should_alert


def test_alert_needs_rate_and_samples():
    assert should_alert(10, 100, 0.1, 50)
    assert not should_alert(5, 5, 0.1, 50)       # high rate, too few samples
    assert not should_alert(1, 100, 0.1, 50)     # enough samples, low rate
