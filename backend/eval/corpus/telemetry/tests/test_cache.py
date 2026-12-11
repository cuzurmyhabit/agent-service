from telemetry.cache import TTLCache


def test_entry_expires_at_ttl():
    c = TTLCache(ttl=10)
    c.set("k", "v", now=100)
    assert c.get("k", now=109.9) == "v"
    assert c.get("k", now=110) is None
