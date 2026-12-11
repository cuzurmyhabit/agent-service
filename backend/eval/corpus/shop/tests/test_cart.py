from shop.cart import Cart


def test_subtotal_multiplies_quantity():
    c = Cart()
    c.add("A", 3, 250)
    c.add("B", 1, 1000)
    assert c.subtotal() == 1750


def test_total_applies_bulk_discount_then_tax():
    c = Cart(tax_bp=1000)
    c.add("A", 10, 100)          # 1000 - 5 % = 950
    assert c.total() == 950 + 95
