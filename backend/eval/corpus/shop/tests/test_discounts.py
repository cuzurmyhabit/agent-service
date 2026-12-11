import pytest

from shop.discounts import apply_percent, bulk_percent


def test_percent_discount_reduces_price():
    assert apply_percent(2000, 15) == 1700
    assert apply_percent(999, 0) == 999


def test_percent_out_of_range():
    with pytest.raises(ValueError):
        apply_percent(100, 101)


def test_bulk_percent_threshold():
    assert bulk_percent(9) == 0
    assert bulk_percent(10) == 5
