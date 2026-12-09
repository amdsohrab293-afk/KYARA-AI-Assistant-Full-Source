from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from config import settings


@dataclass
class Pending:
    token: str
    tool: str
    arguments: dict[str, Any]
    created: float
    future: asyncio.Future = field(repr=False, default=None)
    description: str = ""
    decision: str = ""
    resolved_by: str = ""


class ApprovalBroker:
    """Explicit consent gate for side-effecting tools.

    A side-effecting call parks on a future until the user approves or denies
    it, or the timeout expires. Nothing is ever approved implicitly: a missing
    answer is treated as a denial and the action is cancelled.
    """

    def __init__(self) -> None:
        self._pending: dict[str, Pending] = {}
        self._lock = asyncio.Lock()
        self._log: list[dict[str, Any]] = []

    async def request(self, tool: str, arguments: dict[str, Any], description: str = "") -> str:
        token = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        async with self._lock:
            self._pending[token] = Pending(
                token=token,
                tool=tool,
                arguments=arguments,
                created=time.time(),
                future=loop.create_future(),
                description=description,
            )
        return token

    async def wait(self, token: str, timeout: float | None = None) -> bool:
        limit = settings.tools_approval_timeout if timeout is None else timeout
        async with self._lock:
            entry = self._pending.get(token)
        if entry is None:
            return False
        try:
            return await asyncio.wait_for(asyncio.shield(entry.future), timeout=limit)
        except asyncio.TimeoutError:
            self._audit(token, entry.tool, False, "timeout", "timeout_denied")
            return False
        finally:
            async with self._lock:
                self._pending.pop(token, None)

    async def resolve_detail(
        self, token: str, approved: bool, source: str = ""
    ) -> dict[str, Any]:
        """Resolve a pending approval exactly once, atomically.

        The decision is applied while the lock is held, so two concurrent
        callers cannot both win: the second sees a completed future and is
        refused. Every attempt is recorded for audit, including refusals.
        """
        async with self._lock:
            entry = self._pending.get(token)
            if entry is None:
                self._audit(token, "", approved, source, "unknown_token")
                return {"ok": False, "reason": "unknown_token", "tool": ""}
            if entry.future.done():
                self._audit(token, entry.tool, approved, source, "already_resolved")
                return {"ok": False, "reason": "already_resolved", "tool": entry.tool}
            entry.future.set_result(bool(approved))
            entry.decision = "approved" if approved else "denied"
            entry.resolved_by = source
            self._audit(token, entry.tool, approved, source, "resolved")
            return {"ok": True, "reason": "resolved", "tool": entry.tool}

    async def resolve(self, token: str, approved: bool, source: str = "") -> bool:
        return bool((await self.resolve_detail(token, approved, source)).get("ok"))

    def _audit(
        self, token: str, tool: str, approved: bool, source: str, outcome: str
    ) -> None:
        self._log.append(
            {
                "ts": round(time.time(), 3),
                "token": token,
                "tool": tool,
                "decision": "approved" if approved else "denied",
                "source": source[:200],
                "outcome": outcome,
            }
        )
        if len(self._log) > 200:
            del self._log[:-200]

    def audit(self) -> list[dict[str, Any]]:
        return list(self._log)

    def pending(self) -> list[dict[str, Any]]:
        now = time.time()
        return [
            {
                "token": entry.token,
                "tool": entry.tool,
                "description": entry.description,
                "arguments": entry.arguments,
                "waiting_s": round(now - entry.created, 1),
            }
            for entry in list(self._pending.values())
            if not entry.future.done()
        ]


broker = ApprovalBroker()