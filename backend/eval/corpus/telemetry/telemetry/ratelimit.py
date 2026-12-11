"""Token bucket rate limiter (docs/runtime.md). Time is passed in by the caller."""


class TokenBucket:
    def __init__(self, capacity: float, rate: float, now: float = 0.0):
        self.capacity = capacity
        self.rate = rate
        self.tokens = capacity
        self.updated = now

    def allow(self, now: float) -> bool:
        self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
        self.updated = now
        if self.tokens >= 1:
            self.tokens -= 1
            return True
        return False
