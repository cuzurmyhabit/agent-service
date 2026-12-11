"""TTL cache. Time is passed in by the caller (docs/runtime.md)."""


class TTLCache:
    def __init__(self, ttl: float):
        self.ttl = ttl
        self._items: dict[str, tuple[object, float]] = {}

    def set(self, key: str, value: object, now: float) -> None:
        self._items[key] = (value, now + self.ttl)

    def get(self, key: str, now: float):
        item = self._items.get(key)
        if item is None:
            return None
        value, expires = item
        if now >= expires:
            del self._items[key]
            return None
        return value
