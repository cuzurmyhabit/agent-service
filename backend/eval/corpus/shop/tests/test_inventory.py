from shop.inventory import available, can_fulfil


def test_available_never_negative():
    assert available(10, 3) == 7
    assert available(2, 5) == 0


def test_can_fulfil():
    assert can_fulfil(10, 3, 7)
    assert not can_fulfil(2, 5, 1)
