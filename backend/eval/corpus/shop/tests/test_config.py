from shop.config import load, parse_bool


def test_parse_bool_any_case():
    assert parse_bool("True") and parse_bool(" YES ") and parse_bool("on")
    assert not parse_bool("0") and not parse_bool("nope")


def test_load_defaults_and_overrides():
    s = load({"SHOP_TAX_BP": "825", "SHOP_FREE_SHIPPING": "False"})
    assert s.tax_bp == 825 and s.free_shipping is False and s.currency == "USD"
