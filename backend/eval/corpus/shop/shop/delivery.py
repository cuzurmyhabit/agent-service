"""Delivery estimate in business days (Saturday and Sunday are not business days)."""

from datetime import date, timedelta


def is_business_day(d: date) -> bool:
    return d.weekday() < 5


def business_days_after(start: date, n: int) -> date:
    """The n-th business day after start (start itself is not counted)."""
    d = start
    left = n
    while left > 0:
        d += timedelta(days=1)
        if is_business_day(d):
            left -= 1
    return d
