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


class ApprovalBroker:
    """Explicit consent gate for side-effecting tools.

    A side-effecting call parks on a future until the user approves or denies
    it, or the timeout expires. Nothing is ever approved implicitly: a missing
    answer is treated as a denial and the action is cancelled.
    """

    def __init__(self) -> None:
        self._pending: dict[str, Pending] = {}
        self._lock = asyncio.Lock()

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
            return False
        finally:
            async with self._lock:
                self._pending.pop(token, None)

    async def resolve(self, token: str, approved: bool) -> bool:
        async with self._lock:
            entry = self._pending.get(token)
        if entry is None or entry.future.done():
            return False
        entry.future.set_result(bool(approved))
        return True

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
