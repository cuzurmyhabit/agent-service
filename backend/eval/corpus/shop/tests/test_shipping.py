from shop.shipping import FREE_SHIPPING_CENTS, shipping_cents


def test_weight_bands():
    assert shipping_cents(500, 0) == 300
    assert shipping_cents(2000, 0) == 700
    assert shipping_cents(3500, 0) == 700 + 2 * 200


def test_free_shipping_at_threshold():
    assert shipping_cents(1000, FREE_SHIPPING_CENTS) == 0
    assert shipping_cents(1000, FREE_SHIPPING_CENTS - 1) == 700
    assert shipping_cents(1000, FREE_SHIPPING_CENTS, free_shipping=False) == 700
