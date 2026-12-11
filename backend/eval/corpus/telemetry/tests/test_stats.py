import pytest

from telemetry.stats import mean, percentile


def test_percentile_nearest_rank():
    v = [15, 20, 35, 40, 50]
    assert percentile(v, 30) == 20
    assert percentile(v, 40) == 20
    assert percentile(v, 100) == 50


def test_percentile_empty_and_mean():
    with pytest.raises(ValueError):
        percentile([], 50)
    assert mean([1, 2, 3]) == 2
