from telemetry.ratelimit import TokenBucket


def test_bucket_never_exceeds_capacity():
    b = TokenBucket(capacity=2, rate=1, now=0)
    assert b.allow(100) and b.allow(100)
    assert not b.allow(100)          # long idle time must not bank more than 2 tokens


def test_refill_over_time():
    b = TokenBucket(capacity=1, rate=0.5, now=0)
    assert b.allow(0) and not b.allow(1) and b.allow(2)
