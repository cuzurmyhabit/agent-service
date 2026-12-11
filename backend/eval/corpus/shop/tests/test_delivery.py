from datetime import date

from shop.delivery import business_days_after


def test_skips_weekend():
    friday = date(2026, 3, 6)
    assert business_days_after(friday, 1) == date(2026, 3, 9)   # Monday


def test_counts_from_next_day():
    monday = date(2026, 3, 2)
    assert business_days_after(monday, 5) == date(2026, 3, 9)
