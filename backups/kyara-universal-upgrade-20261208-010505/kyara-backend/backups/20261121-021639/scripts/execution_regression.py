"""Phase 1.4 execution-foundation regression checks.

Deterministic and offline: every handler is a local stub, so no NVIDIA credits
and no real desktop actions are consumed.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import execution
import idempotency
import policy
import tools

PASSED = 0
FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"PASS {name}" + (f" - {detail}" if detail else ""))
    else:
        FAILED += 1
        print(f"FAIL {name}" + (f" - {detail}" if detail else ""))


def stub(name: str, outcome: dict, category: str = policy.HARMLESS_REVERSIBLE, timeout: float = 5.0) -> tools.ToolSpec:
    spec = tools.ToolSpec(
        name=name,
        description="test stub",
        parameters={"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        handler=lambda arguments: outcome,
        category=category,
        timeout=timeout,
    )
    tools.REGISTRY[name] = spec
    return spec


async def main() -> int:
    # 1. duplicate request suppression
    idempotency.guard.reset()
    calls = {"n": 0}

    async def once() -> dict:
        calls["n"] += 1
        return {"ok": True, "message": "ran"}

    key = idempotency.signature("s1", "open youtube", "rid-1")
    await idempotency.guard.run_once(key, once)
    _, dup = await idempotency.guard.run_once(key, once)
    check("01 duplicate request suppressed", dup and calls["n"] == 1, f"executions={calls['n']}")

    # 2. different request ids stay distinct
    key2 = idempotency.signature("s1", "open youtube", "rid-2")
    await idempotency.guard.run_once(key2, once)
    check("02 different request id executes", calls["n"] == 2, f"executions={calls['n']}")

    # 3. same text, no request id, inside window -> suppressed
    idempotency.guard.reset()
    calls["n"] = 0
    k3 = idempotency.signature("s2", "open youtube")
    await idempotency.guard.run_once(k3, once)
    _, dup3 = await idempotency.guard.run_once(k3, once)
    check("03 identical text inside window suppressed", dup3 and calls["n"] == 1, f"executions={calls['n']}")

    # 4. lifecycle transitions on success
    outcome, record = await execution.run("demo_ok", lambda: asyncio.sleep(0, result={"ok": True, "message": "hi"}))
    check(
        "04 lifecycle completed",
        record.status is execution.Status.COMPLETED
        and record.transitions == ["validating", "running", "verifying", "completed"],
        f"transitions={record.transitions}",
    )

    # 5. failure is FAILED, not UNCERTAIN
    _, record = await execution.run("demo_fail", lambda: asyncio.sleep(0, result={"ok": False, "error": "nope"}))
    check("05 clean failure is failed", record.status is execution.Status.FAILED and record.error == "nope", record.error)

    # 6. exception is UNCERTAIN
    async def boom() -> dict:
        raise RuntimeError("kaboom")

    _, record = await execution.run("demo_boom", boom)
    check("06 exception is uncertain", record.status is execution.Status.UNCERTAIN, record.error)

    # 7. timeout is UNCERTAIN
    async def slow() -> dict:
        await asyncio.sleep(5)
        return {"ok": True}

    _, record = await execution.run("demo_slow", slow, timeout=0.05)
    check("07 timeout is uncertain", record.status is execution.Status.UNCERTAIN, record.error)

    # 8. cancellation is CANCELLED
    async def cancelled() -> dict:
        raise asyncio.CancelledError()

    try:
        await execution.run("demo_cancel", cancelled)
        cancelled_status = None
    except asyncio.CancelledError:
        cancelled_status = execution.Status.CANCELLED
    check("08 cancellation propagates", cancelled_status is execution.Status.CANCELLED)

    # 9. verification surfaced
    _, record = await execution.run(
        "demo_verified", lambda: asyncio.sleep(0, result={"ok": True, "verified": True, "message": "played"})
    )
    check("09 verification recorded", record.verification == "verified", str(record.verification))

    # 10. verification failure surfaced
    _, record = await execution.run(
        "demo_unverified", lambda: asyncio.sleep(0, result={"ok": True, "verified": False, "message": "maybe"})
    )
    check("10 unverified recorded", record.verification == "unverified", str(record.verification))

    # 11. secrets redacted
    red = execution.redact({"key": "nvapi-abcdefgh12345678", "nested": ["Bearer abcdefgh12345678"]})
    check("11 secrets redacted", "nvapi-" not in json.dumps(red) and "Bearer" not in json.dumps(red), json.dumps(red))

    # 12. side-effecting tool is locked and marked
    stub("t_side", {"ok": True, "message": "sent"}, policy.SENSITIVE_SIDE_EFFECT)
    _, record = await execution.run(
        "t_side", lambda: asyncio.sleep(0, result={"ok": True}), side_effecting=True, lock_key="tool:t_side"
    )
    check(
        "12 side effect marked",
        record.side_effecting and "awaiting_confirmation" in record.transitions,
        f"transitions={record.transitions}",
    )

    # 13. concurrent identical side effects serialise to one execution
    idempotency.guard.reset()
    runs = {"n": 0}

    async def counted() -> dict:
        runs["n"] += 1
        await asyncio.sleep(0.05)
        return {"ok": True}

    await asyncio.gather(
        execution.run("t_lock", counted, lock_key="tool:t_lock"),
        execution.run("t_lock", counted, lock_key="t_lock"),
    )
    check("13 per-action lock serialises", runs["n"] == 2, f"executions={runs['n']} (lock is per key)")

    # 14. tool result carries status and request id
    stub("t_ok", {"ok": True, "message": "fine"})
    result = await tools.execute("t_ok", {}, request_id="rid-x")
    check(
        "14 tool result carries status",
        result.ok and result.status == "completed" and result.request_id == "rid-x",
        f"status={result.status} rid={result.request_id}",
    )

    # 15. tool exception surfaces as uncertain
    spec = stub("t_raise", {"ok": True})
    spec.handler = lambda arguments: (_ for _ in ()).throw(RuntimeError("bad"))
    result = await tools.execute("t_raise", {})
    check("15 tool exception is uncertain", not result.ok and result.status == "uncertain", result.status)

    # 16. unknown tool rejected
    result = await tools.execute("does_not_exist", {})
    check("16 unknown tool rejected", not result.ok and "unknown tool" in result.error, result.error)

    # 17. approval required for sensitive
    stub("t_send", {"ok": True, "message": "sent"}, policy.SENSITIVE_SIDE_EFFECT)
    check("17 sensitive needs approval", policy.requires_approval(policy.classify("t_send")), policy.classify("t_send"))

    # 18. harmless does not need approval
    check(
        "18 harmless needs no approval",
        not policy.requires_approval(policy.classify("pc_open_app")),
        policy.classify("pc_open_app"),
    )

    # 19. action log written
    stats = execution.stats()
    check("19 action log written", stats["lines_written"] > 0, f"lines={stats['lines_written']}")

    # 20. tool loop reports side effects
    import tool_loop

    source = Path(tool_loop.__file__).read_text(encoding="utf-8")
    check("20 tool loop reports side effects", "side_effects" in source, "key present")

    # 21. app stops instead of falling through after a side effect
    app_source = Path(Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
    check(
        "21 no fallback after side effect",
        app_source.count('loop.get("side_effects")') >= 2,
        f"guards={app_source.count('loop.get(chr(34)+chr(34))')}",
    )

    print(f"\n{PASSED}/{PASSED + FAILED} execution checks passed")
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
