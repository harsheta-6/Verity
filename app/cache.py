from collections import OrderedDict
from collections.abc import Callable
from hashlib import sha256
from threading import Lock
from time import monotonic


def secret_scope(value: str) -> str:
    return sha256(value.encode()).hexdigest()


class TextCache:
    """Store immutable serialized responses with a fixed lifetime and LRU eviction."""

    def __init__(
        self,
        *,
        max_entries: int,
        ttl_seconds: float,
        max_value_bytes: int = 65_536,
        clock: Callable[[], float] = monotonic,
    ):
        self._capacity = max_entries
        self._ttl = ttl_seconds
        self._max_value_bytes = max_value_bytes
        self._clock = clock
        self._entries: OrderedDict[object, tuple[float, str]] = OrderedDict()
        self._lock = Lock()

    def get(self, key: object) -> str | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if expires_at <= self._clock():
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return value

    def put(self, key: object, value: str) -> None:
        if len(value.encode()) > self._max_value_bytes:
            return
        with self._lock:
            self._entries[key] = (self._clock() + self._ttl, value)
            self._entries.move_to_end(key)
            if len(self._entries) > self._capacity:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


schema_cache = TextCache(max_entries=32, ttl_seconds=60)
model_cache = TextCache(max_entries=128, ttl_seconds=300)
