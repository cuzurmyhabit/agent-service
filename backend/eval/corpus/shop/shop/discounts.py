"""Percent and bulk discounts (docs/pricing.md)."""

BULK_MIN_QTY = 10
BULK_PERCENT = 5


def apply_percent(cents: int, percent: int) -> int:
    """Price after a percent discount, truncated to whole cents."""
    if not 0 <= percent <= 100:
        raise ValueError("percent must be within 0..100")
    return cents * (100 - percent) // 100


def bulk_percent(qty: int) -> int:
    return BULK_PERCENT if qty >= BULK_MIN_QTY else 0
