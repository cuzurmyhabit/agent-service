"""Sales tax in basis points (1 bp = 0.01 %)."""


def tax_cents(subtotal_cents: int, rate_bp: int) -> int:
    """Tax on a discounted subtotal, truncated to whole cents."""
    return subtotal_cents * rate_bp // 10000
