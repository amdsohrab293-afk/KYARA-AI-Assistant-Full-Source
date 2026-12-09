"""Unified action execution foundation.

Every tool call passes through :func:`run`, which gives it one lifecycle, one
result shape and one structured log line. The layer is deliberately thin: it
wraps the existing handlers instead of replacing them, so fastpath, planner,
tool loop and direct calls all share the same guarantees.

Lifecycle::

    received -> validating -> [awaiting_confirmation] -> running
             -> verifying -> completed | failed | cancelled | uncertain

``uncertain`` is the important one: a handler that raised or timed out may
already have performed its side effect, so it is never reported as a clean
failure and never retried automatically.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Awaitable, Callable

import idempotency
from config import BASE_DIR


class Status(str, Enum):
    RECEIVED = "received"
    VALIDATING = "validating"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    RUNNING = "running"
    VERIFYING = "verifying"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNCERTAIN = "uncertain"


TERMINAL = {Status.COMPLETED, Status.FAILED, Status.CANCELLED, Status.UNCERTAIN}

_SECRET = re.compile(
    r"(nvapi-[A-Za-z0-9_\-]{8,}|sk-[A-Za-z0-9_\-]{8,}|Bearer\s+[A-Za-z0-9._\-]{8,}"
    r"|\b[A-Za-z0-9_\-]{32,}\b)",
    re.IGNORECASE,
)


def redact(value: Any) -> Any:
    """Strip anything that looks like a credential before it reaches a log."""
    if isinstance(value, str):
        return _SECRET.sub("<redacted>", value)
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value


@dataclass
class ActionRecord:
    request_id: str
    action: str
    status: Status = Status.RECEIVED
    summary: str = ""
    verification: str | None = None
    error: str = ""
    duration_ms: int = 0
    attempts: int = 0
    duplicate: bool = False
    side_effecting: bool = False
    transitions: list[str] = field(default_factory=list)

    def move(self, status: Status) -> None:
        self.status = status
        self.transitions.append(status.value)

    def as_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "action": self.action,
            "status": self.status.value,
            "summary": self.summary,
            "verification": self.verification,
            "error": self.error,
            "duration_ms": self.duration_ms,
            "attempts": self.attempts,
            "duplicate": self.duplicate,
            "side_effecting": self.side_effecting,
            "transitions": list(self.transitions),
        }


class ActionLog:
    """Append-only JSONL log of action lifecycles."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (BASE_DIR / "logs" / "actions.log")
        self._lock = asyncio.Lock()
        self._written = 0

    async def write(self, record: ActionRecord) -> None:
        line = json.dumps(
            {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **redact(record.as_dict())},
            ensure_ascii=False,
            default=str,
        )
        async with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
                self._written += 1
            except OSError:
                return

    def stats(self) -> dict[str, Any]:
        return {"path": str(self.path), "lines_written": self._written}


log = ActionLog()


def new_request_id() -> str:
    return uuid.uuid4().hex[:16]


async def run(
    action: str,
    factory: Callable[[], Awaitable[Any]],
    *,
    request_id: str | None = None,
    timeout: float | None = None,
    side_effecting: bool = False,
    lock_key: str | None = None,
    summarise: Callable[[Any], str] | None = None,
) -> tuple[Any, ActionRecord]:
    """Execute ``factory`` under the standard lifecycle and log the outcome.

    ``lock_key`` serialises concurrent calls for the same action so a side
    effect cannot run twice in parallel.
    """
    record = ActionRecord(
        request_id=request_id or new_request_id(),
        action=action,
        side_effecting=side_effecting,
    )
    started = time.monotonic()

    def finish(status: Status, summary: str = "", error: str = "", verification: str | None = None) -> None:
        record.move(status)
        record.summary = summary
        record.error = error
        record.verification = verification
        record.duration_ms = int((time.monotonic() - started) * 1000)

    record.move(Status.VALIDATING)
    if side_effecting:
        record.move(Status.AWAITING_CONFIRMATION)

    async def call() -> Any:
        record.move(Status.RUNNING)
        record.attempts += 1
        if timeout is None:
            return await factory()
        return await asyncio.wait_for(factory(), timeout=timeout)

    try:
        if lock_key:
            # A queued wait behind another holder of the same tool lock used to
            # be unbounded, so stacked commands crossed the 90s task watchdog
            # and surfaced as "timed out" without ever starting. Bound the WAIT
            # itself: if the lock doesn't free up in time, fail fast with the
            # real reason (the tool's own execution timeout still applies after
            # acquisition, so a legitimately slow-but-progressing run is safe).
            lock = idempotency.guard.action_lock(lock_key)
            try:
                await asyncio.wait_for(lock.acquire(), timeout=15.0)
            except asyncio.TimeoutError:
                finish(
                    Status.FAILED,
                    error=f"{action} queued behind another {lock_key.split(':')[-1]} request for over 15s; not started",
                )
                await log.write(record)
                return None, record
            try:
                outcome = await call()
            finally:
                lock.release()
        else:
            outcome = await call()
    except asyncio.TimeoutError:
        finish(Status.UNCERTAIN, error=f"{action} timed out")
        await log.write(record)
        return None, record
    except asyncio.CancelledError:
        finish(Status.CANCELLED, error=f"{action} was cancelled")
        await log.write(record)
        raise
    except Exception as exc:  # noqa: BLE001 - the lifecycle must survive any handler
        finish(Status.UNCERTAIN, error=f"{action} raised {type(exc).__name__}")
        await log.write(record)
        return None, record

    record.move(Status.VERIFYING)
    ok = bool(outcome.get("ok")) if isinstance(outcome, dict) else True
    outcome_status = str(outcome.get("status") or "").lower() if isinstance(outcome, dict) else ""
    verification = None
    if isinstance(outcome, dict):
        raw = outcome.get("verified")
        if isinstance(raw, bool):
            verification = "verified" if raw else "unverified"
        elif isinstance(raw, str) and raw:
            verification = raw
    summary = summarise(outcome) if summarise else _default_summary(outcome)
    if not ok or outcome_status == "failed":
        error = ""
        if isinstance(outcome, dict):
            error = str(outcome.get("error") or outcome.get("message") or "")
        finish(Status.FAILED, summary=summary, error=error, verification=verification)
    elif outcome_status == "uncertain":
        error = ""
        if isinstance(outcome, dict):
            error = str(outcome.get("error") or outcome.get("message") or "")
        finish(Status.UNCERTAIN, summary=summary, error=error, verification=verification)
    else:
        finish(Status.COMPLETED, summary=summary, verification=verification)
    await log.write(record)
    return outcome, record


def _default_summary(outcome: Any) -> str:
    if isinstance(outcome, dict):
        for key in ("message", "summary", "reply", "error"):
            value = outcome.get(key)
            if value:
                return str(value)[:200]
        return "ok" if outcome.get("ok") else "no message"
    return str(outcome)[:200]


def stats() -> dict[str, Any]:
    return log.stats()
