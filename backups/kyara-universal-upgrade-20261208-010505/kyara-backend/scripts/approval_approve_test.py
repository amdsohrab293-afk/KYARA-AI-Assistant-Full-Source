"""Isolated APPROVE-flow harness for the approval broker.

Runs on its own port with its own process, so production 8802/7865/8787 are
never touched. The dummy tool is registered only in this process and its
handler only increments an in-memory counter. Nothing external happens.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import uvicorn
from fastapi import FastAPI, Request

import approval
import policy
import tools

PORT = 8811
TOOL = "kyara_approval_test"
COUNTER: dict[str, int] = {"count": 0}
TRIGGERED: dict[str, Any] = {"token": "", "request_id": "", "started": 0.0}


def _handler(arguments: dict[str, Any]) -> dict[str, Any]:
    COUNTER["count"] += 1
    return {
        "ok": True,
        "message": f"dummy executed (count={COUNTER['count']})",
        "count": COUNTER["count"],
    }


tools.REGISTRY[TOOL] = tools.ToolSpec(
    name=TOOL,
    description="This is only a test. No real-world action will happen.",
    parameters={
        "type": "object",
        "properties": {"dummy": {"type": "boolean"}},
        "additionalProperties": False,
    },
    handler=_handler,
    category=policy.SENSITIVE_SIDE_EFFECT,
    timeout=30.0,
)

app = FastAPI(title="kyara-approval-approve-test")


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "port": PORT, "tool": TOOL, "count": COUNTER["count"]}


@app.post("/api/tools/approval-test")
async def trigger() -> dict[str, Any]:
    if approval.broker.pending():
        return {"ok": False, "error": "a pending approval already exists"}
    if COUNTER["count"]:
        return {"ok": False, "error": "counter already advanced; restart the harness"}
    request_id = f"approve-test-{int(time.time())}"
    TRIGGERED["request_id"] = request_id
    TRIGGERED["started"] = time.time()

    async def run() -> None:
        await tools.execute(TOOL, {"dummy": True}, request_id=request_id)

    asyncio.create_task(run())
    token = ""
    for _ in range(40):
        await asyncio.sleep(0.05)
        pending = approval.broker.pending()
        if pending:
            token = str(pending[0]["token"])
            break
    TRIGGERED["token"] = token
    return {
        "ok": bool(token),
        "token": token,
        "tool": TOOL,
        "dummy": True,
        "request_id": request_id,
        "count": COUNTER["count"],
    }


@app.get("/api/tools/pending")
async def pending() -> dict[str, Any]:
    return {"pending": approval.broker.pending()}


@app.post("/api/tools/approve")
async def approve(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    token = str(payload.get("token") or "").strip()
    if not token:
        return {"ok": False, "error": "token is required"}
    approved = bool(payload.get("approved"))
    client = request.client.host if request.client else "?"
    source = "|".join(
        [
            f"{client}:{getattr(request.client, 'port', '')}",
            str(request.headers.get("origin") or "-"),
            str(request.headers.get("referer") or "-"),
            str(request.headers.get("user-agent") or "-")[:60],
        ]
    )
    detail = await approval.broker.resolve_detail(token, approved, source)
    return {
        "ok": bool(detail.get("ok")),
        "token": token,
        "approved": approved,
        "reason": detail.get("reason"),
        "tool": detail.get("tool"),
    }


@app.get("/api/tools/approval-audit")
async def audit() -> dict[str, Any]:
    return {"audit": approval.broker.audit()}


@app.get("/api/tools/counter")
async def counter() -> dict[str, Any]:
    return {
        "count": COUNTER["count"],
        "token": TRIGGERED["token"],
        "request_id": TRIGGERED["request_id"],
        "pending": len(approval.broker.pending()),
    }


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="info")
