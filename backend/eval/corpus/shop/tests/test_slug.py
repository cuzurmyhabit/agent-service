from shop.slug import slugify


def test_slugify_lowercases_and_joins():
    assert slugify("Blue Coffee Mug") == "blue-coffee-mug"
    assert slugify("  10% OFF -- Sale! ") == "10-off-sale"
