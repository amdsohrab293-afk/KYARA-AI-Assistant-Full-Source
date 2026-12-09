"""TTL response cache for the API Hub.

Keys are derived from provider, endpoint and the validated parameters, so two
different queries can never share an entry and a cached body is never served
for a different provider. Entries expire on the provider's catalog TTL.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Any

_MAX_ENTRIES = 256


def key(provider: str, endpoint: str, params: dict[str, Any] | None = None) -> str:
    payload = json.dumps(
        {
            "provider": str(provider or ""),
            "endpoint": str(endpoint or ""),
            "params": params or {},
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class Cache:
    def __init__(self, max_entries: int = _MAX_ENTRIES) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, tuple[float, Any]] = {}
        self._max = max(1, int(max_entries))
        self.hits = 0
        self.misses = 0

    def _prune(self, now: float) -> None:
        for k, (expires, _) in list(self._items.items()):
            if expires <= now:
                self._items.pop(k, None)
        while len(self._items) > self._max:
            oldest = min(self._items.items(), key=lambda kv: kv[1][0])[0]
            self._items.pop(oldest, None)

    def get(self, cache_key: str, now: float | None = None) -> Any | None:
        stamp = time.time() if now is None else float(now)
        with self._lock:
            hit = self._items.get(str(cache_key))
            if hit is None:
                self.misses += 1
                return None
            expires, value = hit
            if expires <= stamp:
                self._items.pop(str(cache_key), None)
                self.misses += 1
                return None
            self.hits += 1
            return value

    def put(self, cache_key: str, value: Any, ttl: int, now: float | None = None) -> None:
        if int(ttl) <= 0:
            return
        stamp = time.time() if now is None else float(now)
        with self._lock:
            self._items[str(cache_key)] = (stamp + int(ttl), value)
            self._prune(stamp)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self.hits = 0
            self.misses = 0

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {"entries": len(self._items), "hits": self.hits, "misses": self.misses, "max": self._max}


cache = Cache()
