"""Approval lifecycle regression: survive long loops, resolve once, audit.

Mocked in-process tests (no real WhatsApp, no network): the WhatsApp adapter
stub records executions. Covers approve->execute once, deny->cancelled,
timeout->cancelled+audited, duplicate resolve refused, keepalive emission.
"""

import asyncio
import os
import sys
from pathlib import Path

# The broker lifecycle is only exercised in gate mode; auto-approve (the
# default since 2026-11-28) executes sensitive tools without parking.
os.environ.setdefault("KYARA_TOOLS_AUTO_APPROVE", "0")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import approval  # noqa: E402
import config  # noqa: E402
import tools  # noqa: E402

results: list[tuple[bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((ok, name if ok else f"{name} :: {detail}"))
    print(("PASS" if ok else "FAIL"), name, detail)


CALLS: list[dict] = []


def fake_uia(payload: dict, *a, **k):
    CALLS.append(dict(payload))
    return {"ok": True, "message": "sent" if payload.get("send") else "typed", "results": [], "diagnostics": {}}


async def main() -> int:
    real_uia = tools._uia_subprocess
    tools._uia_subprocess = fake_uia
    try:
        # 1. approve -> executes exactly once, context preserved
        task = asyncio.create_task(
            tools.execute("pc_whatsapp_send", {"contact": "Test", "message": "main aaj late aaunga"})
        )
        await asyncio.sleep(0.2)
        pend = approval.broker.pending()
        check("1 pending visible with context", len(pend) == 1 and pend[0]["tool"] == "pc_whatsapp_send"
              and pend[0]["arguments"].get("contact") == "Test"
              and pend[0]["arguments"].get("message") == "main aaj late aaunga", str(pend))
        token = pend[0]["token"]
        first = await approval.broker.resolve_detail(token, True, source="test")
        check("2 first resolve ok", first.get("ok") is True and first.get("tool") == "pc_whatsapp_send", str(first))
        res = await task
        check("3 executed exactly once", len(CALLS) == 1 and res.ok, str(res.content)[:80])
        second = await approval.broker.resolve_detail(token, True, source="test-dup")
        check("4 duplicate resolve refused", second.get("ok") is False and second.get("reason") in ("already_resolved", "unknown_token"), str(second))

        # 2. deny -> cancelled, no execution
        task2 = asyncio.create_task(
            tools.execute("pc_whatsapp_send", {"contact": "Test", "message": "no send"})
        )
        await asyncio.sleep(0.2)
        pend2 = approval.broker.pending()
        ok_deny = await approval.broker.resolve(pend2[0]["token"], False, source="test")
        res2 = await task2
        data2 = res2.content
        check("5 deny cancels without execution", ok_deny and len(CALLS) == 1
              and '"ok": false' in data2 and "not approved" in data2, data2[:90])

        # 3. timeout -> cancelled + audited
        import dataclasses
        old_timeout = config.settings.tools_approval_timeout
        config.settings = dataclasses.replace(config.settings, tools_approval_timeout=0.2)
        tools.settings = config.settings
        approval.settings = config.settings
        try:
            res3 = await tools.execute("pc_whatsapp_send", {"contact": "Test", "message": "late decision"})
        finally:
            config.settings = dataclasses.replace(config.settings, tools_approval_timeout=old_timeout)
            tools.settings = config.settings
            approval.settings = config.settings
        audit = approval.broker.audit()
        timeout_rows = [r for r in audit if r.get("outcome") == "timeout_denied"]
        check("6 timeout denies and is audited", len(CALLS) == 1 and "not approved" in res3.content and timeout_rows, str(res3.content)[:80])

        # 4. late resolve after timeout -> unknown_token, still one execution
        late = await approval.broker.resolve_detail("nonexistent", True, source="late")
        check("7 late/unknown token refused", late.get("ok") is False and late.get("reason") == "unknown_token", str(late))

        # 5. keepalive emitted during long inner awaits
        from app import _with_keepalive

        async def slow_source():
            yield "event: route\n"
            await asyncio.sleep(1.2)
            yield "event: delta\n"

        got = []
        async for frame in _with_keepalive(slow_source(), interval=0.2):
            got.append(frame)
        keepalives = sum(1 for f in got if f.startswith(": keepalive"))
        check("8 keepalive during long waits", keepalives >= 3 and got[-1] == "event: delta\n", f"frames={len(got)} ka={keepalives}")

        # 6. default timeout actually raised (survives long loops)
        check("9 approval timeout >= 900s", config.settings.tools_approval_timeout >= 900.0, str(config.settings.tools_approval_timeout))
    finally:
        tools._uia_subprocess = real_uia

    passed = sum(1 for ok, _ in results if ok)
    print(f"{passed}/{len(results)} approval-lifecycle checks passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
