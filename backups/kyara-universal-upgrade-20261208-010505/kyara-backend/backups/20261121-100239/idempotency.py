"""Single-owner execution guard for Kyara.

Two layers:

* request idempotency - an identical (session, action) request inside a short
  window returns the first result instead of running again;
* per-action locks - concurrent requests for the same action serialise, and the
  second one re-checks the window after acquiring the lock, so a side effect
  can only ever be performed once.

The window is deliberately short so a user who genuinely repeats a command a
few seconds later still gets a fresh execution.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from typing import Any, Awaitable, Callable

WINDOW = float(os.environ.get("KYARA_IDEMPOTENCY_WINDOW", "2.5"))
_MAX_ENTRIES = 512

_PUNCT = re.compile(r"[^\w\s]+", re.UNICODE)
_SPACE = re.compile(r"\s+")


def signature(session: str, message: str, request_id: str | None = None) -> str:
    """Stable key for one logical request.

    A caller-supplied ``request_id`` identifies a genuine network retry, so two
    requests carrying the same id collapse into one execution while two
    different ids stay distinct even when their text is identical.
    """
    if request_id:
        return f"{session or 'default'}|rid:{request_id}"
    text = _PUNCT.sub(" ", (message or "").lower())
    text = _SPACE.sub(" ", text).strip()
    return f"{session or 'default'}|{text}"


class Guard:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._recent: dict[str, tuple[float, Any]] = {}
        self._action_locks: dict[str, asyncio.Lock] = {}
        self._executions: dict[str, int] = {}
        self._duplicates = 0

    def _prune(self, now: float) -> None:
        if len(self._recent) <= _MAX_ENTRIES:
            return
        for key, (stamp, _) in list(self._recent.items()):
            if now - stamp > WINDOW * 4:
                self._recent.pop(key, None)

    async def claim(self, key: str) -> tuple[bool, Any]:
        """Return (is_duplicate, cached_result)."""
        now = time.monotonic()
        async with self._lock:
            self._prune(now)
            hit = self._recent.get(key)
            if hit is not None and now - hit[0] <= WINDOW:
                self._duplicates += 1
                return True, hit[1]
            return False, None

    async def record(self, key: str, value: Any) -> None:
        async with self._lock:
            self._recent[key] = (time.monotonic(), value)
            self._executions[key] = self._executions.get(key, 0) + 1

    def action_lock(self, key: str) -> asyncio.Lock:
        lock = self._action_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._action_locks[key] = lock
        return lock

    async def run_once(
        self,
        key: str,
        factory: Callable[[], Awaitable[Any]],
    ) -> tuple[Any, bool]:
        """Execute ``factory`` at most once per window. Returns (result, duplicate)."""
        duplicate, cached = await self.claim(key)
        if duplicate:
            return cached, True
        async with self.action_lock(key):
            duplicate, cached = await self.claim(key)
            if duplicate:
                return cached, True
            value = await factory()
            await self.record(key, value)
            return value, False

    def stats(self) -> dict[str, Any]:
        return {
            "window_s": WINDOW,
            "tracked": len(self._recent),
            "duplicates_suppressed": self._duplicates,
            "executions": dict(list(self._executions.items())[-10:]),
        }

    def reset(self) -> None:
        self._recent.clear()
        self._executions.clear()
        self._duplicates = 0


guard = Guard()
