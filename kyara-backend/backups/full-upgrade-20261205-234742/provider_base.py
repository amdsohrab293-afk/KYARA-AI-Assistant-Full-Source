"""Shared primitives for the dual master controllers.

One place for the rate window, cooldown, circuit breaker and secret scrubbing
that both master providers need. Specialists keep using ``nvidia_router``
unchanged; this module never touches that path.
"""

from __future__ import annotations

import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

HEALTHY = "HEALTHY"
DEGRADED = "DEGRADED"
OPEN = "OPEN"
HALF_OPEN = "HALF_OPEN"

FAILOVER_STATUS = {408, 429, 500, 502, 503, 504}
AUTH_STATUS = {401, 403}
BAD_REQUEST_STATUS = {400, 404, 422}

_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"AQ\.[A-Za-z0-9_\-]{16,}"),
    re.compile(r"AIza[A-Za-z0-9_\-]{16,}"),
    re.compile(r"(?i)(authorization|api[-_]?key|x-goog-api-key)\s*[:=]\s*\S+"),
)


def scrub(text: Any) -> str:
    """Remove anything that looks like a credential from a message."""
    out = str(text or "")
    for pattern in _SECRET_PATTERNS:
        out = pattern.sub("<redacted>", out)
    return out


def log_attempt(
    provider: str,
    slot_id: str,
    model: str,
    status: Any,
    category: str,
    attempt: int,
) -> None:
    """Record one master API attempt. Never includes keys, headers or bodies."""
    import json as _json
    import sys as _sys

    record = {
        "event": "master_attempt",
        "provider": str(provider or ""),
        "slot": str(slot_id or ""),
        "model": str(model or ""),
        "status": status if isinstance(status, int) else None,
        "category": scrub(category),
        "attempt": int(attempt),
    }
    try:
        print("[master] " + _json.dumps(record, ensure_ascii=False), file=_sys.stderr, flush=True)
    except Exception:
        pass


@dataclass
class MasterSlot:
    """One master model endpoint with its own quota window and breaker."""

    index: int
    slot_id: str
    provider: str
    model_id: str
    credential_ref: str
    rpm: int = 60
    window_seconds: float = 60.0
    cooldown_seconds: float = 30.0
    timeout: float = 60.0
    enabled: bool = True
    window: deque[float] = field(default_factory=deque)
    cooldown_until: float = 0.0
    consecutive_failures: int = 0
    disabled: bool = False
    last_error: str = ""
    attempts: int = 0
    successes: int = 0
    failures: int = 0
    last_used: float = 0.0
    last_success: float = 0.0
    probe_in_flight: bool = False

    def prune(self, now: float) -> None:
        cutoff = now - self.window_seconds
        while self.window and self.window[0] < cutoff:
            self.window.popleft()

    def available(self, now: float) -> bool:
        if not self.enabled or self.disabled:
            return False
        if now < self.cooldown_until:
            return False
        self.prune(now)
        return len(self.window) < max(1, self.rpm)

    def state(self, now: float) -> str:
        if self.disabled:
            return OPEN
        if self.consecutive_failures >= 3:
            return HALF_OPEN
        if now < self.cooldown_until:
            return DEGRADED
        return HEALTHY

    def record_use(self, now: float) -> None:
        self.prune(now)
        self.window.append(now)
        self.last_used = now
        self.attempts += 1

    def record_success(self, now: float) -> None:
        self.successes += 1
        self.consecutive_failures = 0
        self.last_success = now
        self.probe_in_flight = False
        self.last_error = ""
        self.cooldown_until = 0.0

    def record_failure(self, now: float, error: str, retry_after: float | None = None) -> None:
        self.failures += 1
        self.consecutive_failures += 1
        self.last_error = scrub(error)[:200]
        self.probe_in_flight = False
        wait = retry_after if retry_after is not None else self.cooldown_seconds
        self.cooldown_until = now + max(0.0, wait)

    def disable(self, error: str) -> None:
        self.disabled = True
        self.last_error = scrub(error)[:200]

    def status(self, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        self.prune(now)
        return {
            "slot": self.slot_id,
            "provider": self.provider,
            "model": self.model_id,
            "credential": self.credential_ref,
            "state": self.state(now),
            "available": self.available(now),
            "rpm_limit": self.rpm,
            "in_window": len(self.window),
            "cooldown_s": max(0, round(self.cooldown_until - now, 1)),
            "timeout_s": self.timeout,
            "attempts": self.attempts,
            "successes": self.successes,
            "failures": self.failures,
            "disabled": self.disabled,
            "last_error": self.last_error,
        }


def retry_after_seconds(headers: Any) -> float | None:
    """Honour a Retry-After header when the provider sends one."""
    try:
        raw = headers.get("retry-after") if headers is not None else None
    except Exception:
        return None
    if not raw:
        return None
    try:
        return max(0.0, float(str(raw).strip()))
    except (TypeError, ValueError):
        return None


def backoff_seconds(attempt: int, base: float = 1.0, cap: float = 20.0) -> float:
    """Bounded exponential backoff."""
    return min(cap, base * (2 ** max(0, attempt - 1)))
