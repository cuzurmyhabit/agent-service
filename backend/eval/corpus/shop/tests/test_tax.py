from shop.tax import tax_cents


def test_tax_in_basis_points():
    assert tax_cents(10000, 1000) == 1000   # 10 %
    assert tax_cents(999, 825) == 82        # 8.25 %, truncated
