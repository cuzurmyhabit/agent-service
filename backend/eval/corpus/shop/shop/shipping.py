"""Shipping fee by weight band, free above a subtotal threshold (docs/shipping.md)."""

FREE_SHIPPING_CENTS = 5000


def shipping_cents(weight_g: int, subtotal_cents: int, free_shipping: bool = True) -> int:
    if free_shipping and subtotal_cents >= FREE_SHIPPING_CENTS:
        return 0
    if weight_g <= 500:
        return 300
    if weight_g <= 2000:
        return 700
    extra_kg = -(-(weight_g - 2000) // 1000)  # started kilograms
    return 700 + 200 * extra_kg
