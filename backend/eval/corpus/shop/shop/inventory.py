"""Stock availability."""


def available(on_hand: int, reserved: int) -> int:
    """Units that can still be sold. Never negative."""
    return max(0, on_hand - reserved)


def can_fulfil(on_hand: int, reserved: int, qty: int) -> bool:
    return available(on_hand, reserved) >= qty
