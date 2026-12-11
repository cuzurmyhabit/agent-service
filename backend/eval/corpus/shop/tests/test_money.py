from shop.money import format_cents, to_cents


def test_to_cents_rounds_to_nearest_cent():
    assert to_cents("19.99") == 1999
    assert to_cents("0.005") == 1


def test_format_cents():
    assert format_cents(1999) == "19.99 USD"
    assert format_cents(-5, "EUR") == "-0.05 EUR"
