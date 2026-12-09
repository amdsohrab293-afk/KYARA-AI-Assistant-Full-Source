"""Adaptive Tool Execution System regression suite (Phase 8).

Covers all 14 required scenarios using mocked LLM completions and stubbed tool handlers.
Never sends real WhatsApp messages or modifies real user contacts/files.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app as kyara_app  # noqa: E402
import orchestrator  # noqa: E402
import permissions  # noqa: E402
import policy  # noqa: E402
import task_checkpoint  # noqa: E402
import task_engine  # noqa: E402
import tool_loop  # noqa: E402
import tools  # noqa: E402
from config import settings  # noqa: E402

_CHECKS: list[tuple[bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _CHECKS.append((bool(ok), name))
    print(("PASS" if ok else "FAIL"), name, detail)


def _tc(cid: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


async def _mocked(fake_complete: Any, stubs: dict[str, Any], coro_fn: Any) -> Any:
    orig_complete = orchestrator.orchestrator.complete
    orig_handlers: dict[str, Any] = {}
    for name, fn in stubs.items():
        orig_handlers[name] = tools.REGISTRY[name].handler
        tools.REGISTRY[name].handler = fn
    orchestrator.orchestrator.complete = fake_complete
    try:
        return await coro_fn()
    finally:
        orchestrator.orchestrator.complete = orig_complete
        for name, fn in orig_handlers.items():
            tools.REGISTRY[name].handler = fn


async def test_1_simple_within_10_rounds() -> None:
    r = 0

    async def fake(msgs, **kw):
        nonlocal r
        r += 1
        if r == 1:
            return {"reply": "", "error": None, "tool_calls": [_tc("s1", "pc_battery", {})]}
        return {"reply": "Battery is 100%.", "error": None, "tool_calls": []}

    res = await _mocked(
        fake,
        {"pc_battery": lambda a: {"ok": True, "percent": 100}},
        lambda: tool_loop.run([{"role": "system", "content": kyara_app.SYSTEM_PROMPT}, {"role": "user", "content": "check battery"}]),
    )
    check(
        "01 simple task within 10 rounds",
        res["error"] is None and res["rounds"] == 2 and res["budget"]["complexity"] == "simple" and res["budget"]["initial_rounds"] == 10,
        f"budget={res.get('budget')}",
    )


async def test_2_medium_over_10_rounds() -> None:
    r = 0

    async def fake(msgs, **kw):
        nonlocal r
        r += 1
        if r <= 12:
            return {"reply": "", "error": None, "tool_calls": [_tc(f"m{r}", "pc_win_keys", {"title": "App", "keys": f"{r}"})]}
        return {"reply": "Completed 12 medium steps.", "error": None, "tool_calls": []}

    res = await _mocked(
        fake,
        {"pc_win_keys": lambda a: {"ok": True}},
        lambda: tool_loop.run([
            {"role": "system", "content": kyara_app.SYSTEM_PROMPT},
            {"role": "user", "content": "Save WhatsApp number 7667393215 as Agarwal and send Hi"},
        ]),
    )
    check(
        "02 medium task completes >10 rounds cleanly",
        res["error"] is None and res["rounds"] == 13 and res["budget"]["complexity"] == "medium" and res["budget"]["initial_rounds"] == 20,
        f"rounds={res['rounds']} complexity={res['budget']['complexity']}",
    )


async def test_3_and_9_and_14_checkpoint_resume_restart() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cp_path = Path(tmp) / "cp.json"
        side_calls: list[str] = []
        r = 0

        async def window1(msgs, **kw):
            nonlocal r
            r += 1
            if kw.get("tools") is None:
                return {"reply": "", "error": "synth skipped", "tool_calls": []}
            if r == 1:
                return {"reply": "", "error": None, "tool_calls": [_tc("c1", "pc_mouse", {"action": "click", "x": 100, "y": 200})]}
            if r == 2:
                return {"reply": "", "error": None, "tool_calls": [_tc("c2", "pc_win_type", {"title": "App", "text": "7667393215"})]}
            return {"reply": "", "error": None, "tool_calls": [_tc("c3", "pc_win_keys", {"title": "App", "keys": "{Tab}"})]}

        stubs = {
            "pc_mouse": lambda a: (side_calls.append("mouse"), {"ok": True})[1],
            "pc_win_type": lambda a: (side_calls.append(f"type:{a.get('text')}"), {"ok": True})[1],
            "pc_win_keys": lambda a: (side_calls.append(f"keys:{a.get('keys')}"), {"ok": True})[1],
        }

        res1 = await _mocked(
            window1,
            stubs,
            lambda: tool_loop.run(
                [{"role": "system", "content": kyara_app.SYSTEM_PROMPT}, {"role": "user", "content": "Save number 7667393215 as Agarwal and send Hi"}],
                max_rounds=2,
                session="sess_cp",
                checkpoint_path=cp_path,
            ),
        )
        loaded = task_checkpoint.load_checkpoint("sess_cp", path=cp_path)
        check(
            "03 complex task saves persistent checkpoint",
            res1.get("checkpointed") is True and loaded is not None and "7667393215" in loaded["protected_values"]["numbers"],
            f"cp={loaded is not None}",
        )

        # Simulate backend restart: fresh ExecutionState, resume=True reading from cp_path
        r2 = 0

        async def window2(msgs, **kw):
            nonlocal r2
            r2 += 1
            if r2 == 1:
                # Model mistakenly tries to re-run already completed pc_win_type
                return {"reply": "", "error": None, "tool_calls": [_tc("r1", "pc_win_type", {"title": "App", "text": "7667393215"})]}
            if r2 == 2:
                return {"reply": "", "error": None, "tool_calls": [_tc("r2", "pc_win_type", {"title": "App", "text": "Agarwal"})]}
            return {"reply": "Resumed and typed Agarwal without repeating 7667393215.", "error": None, "tool_calls": []}

        res2 = await _mocked(
            window2,
            stubs,
            lambda: tool_loop.run(
                [{"role": "system", "content": kyara_app.SYSTEM_PROMPT}, {"role": "user", "content": "resume"}],
                session="sess_cp",
                checkpoint_path=cp_path,
                resume=True,
            ),
        )
        check(
            "09 resume never repeats completed side effects",
            side_calls.count("type:7667393215") == 1 and "type:Agarwal" in side_calls,
            f"side_calls={side_calls}",
        )
        check(
            "14 checkpoint recovery after simulated restart clears on completion",
            res2["error"] is None and task_checkpoint.load_checkpoint("sess_cp", path=cp_path) is None,
            f"reply={res2['reply']}",
        )


async def test_4_and_5_failover_and_rpm_isolation() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cp_path = Path(tmp) / "cp_fail.json"
        call_n = 0

        async def failover_ok(msgs, **kw):
            nonlocal call_n
            call_n += 1
            if call_n == 1:
                return {"reply": "", "error": None, "tool_calls": [_tc("f1", "pc_win_list", {})]}
            # Simulate orchestrator returning result after internal failover (429 -> secondary model)
            return {"reply": "Completed after model failover.", "error": None, "tool_calls": [], "model": "secondary"}

        res_ok = await _mocked(
            failover_ok,
            {"pc_win_list": lambda a: {"ok": True, "windows": [{"title": "Notepad"}]}},
            lambda: tool_loop.run([{"role": "system", "content": kyara_app.SYSTEM_PROMPT}, {"role": "user", "content": "list windows"}]),
        )
        check("04 model failover preserves tool history and finishes", res_ok["error"] is None and res_ok["tool_calls"] == 1)

        # 5. All models RPM-exhausted after 1 tool call -> provider_error separated from round limit
        step_n = 0

        async def rpm_exhausted(msgs, **kw):
            nonlocal step_n
            step_n += 1
            if step_n == 1:
                return {"reply": "", "error": None, "tool_calls": [_tc("r1", "pc_win_list", {})]}
            return {"reply": None, "error": "429 rpm exhausted on all slots", "tool_calls": []}

        res_rpm = await _mocked(
            rpm_exhausted,
            {"pc_win_list": lambda a: {"ok": True, "windows": []}},
            lambda: tool_loop.run(
                [{"role": "system", "content": kyara_app.SYSTEM_PROMPT}, {"role": "user", "content": "list windows"}],
                session="sess_rpm",
                checkpoint_path=cp_path,
            ),
        )
        cp = task_checkpoint.load_checkpoint("sess_rpm", path=cp_path)
        check(
            "05 RPM exhaustion tracked separately from tool-round exhaustion",
            res_rpm.get("provider_error") is True and res_rpm["budget"]["provider_errors"] == 1 and cp is not None and cp["status"] == "provider_blocked",
            f"budget={res_rpm.get('budget')} cp_status={cp['status'] if cp else None}",
        )


async def test_6_7_8_13_efficiency_and_synthesis() -> None:
    # 6. Duplicate inspection prevented
    r = 0

    async def dup(msgs, **kw):
        nonlocal r
        r += 1
        if r <= 2:
            return {"reply": "", "error": None, "tool_calls": [_tc(f"d{r}", "pc_screen_understand", {"title": "App"})]}
        return {"reply": "Done.", "error": None, "tool_calls": []}

    res_dup = await _mocked(
        dup,
        {"pc_screen_understand": lambda a: {"ok": True, "controls": ["Save"]}},
        lambda: tool_loop.run([{"role": "system", "content": kyara_app.SYSTEM_PROMPT}, {"role": "user", "content": "inspect App"}]),
    )
    check("06 duplicate tool-call prevention", res_dup["tool_calls"] == 1 and res_dup["error"] is None)

    # 7. No-progress loop detection
    async def noprogress(msgs, **kw):
        return {"reply": "", "error": None, "tool_calls": [_tc("np", "pc_battery", {})]}

    res_np = await _mocked(
        noprogress,
        {"pc_battery": lambda a: {"ok": True, "percent": 100}},
        lambda: tool_loop.run([{"role": "system", "content": kyara_app.SYSTEM_PROMPT}, {"role": "user", "content": "check battery"}]),
    )
    check("07 no-progress loop detection stops early", res_np["error"] is not None and res_np["rounds"] < 10, f"rounds={res_np['rounds']}")

    # 8. Final response after successful actions at budget limit
    r8 = 0

    async def synth_ok(msgs, **kw):
        nonlocal r8
        r8 += 1
        if kw.get("tools") is None:
            return {"reply": "Typed Hi successfully.", "error": None, "tool_calls": []}
        return {"reply": "", "error": None, "tool_calls": [_tc("t1", "pc_win_type", {"title": "App", "text": "Hi"})]}

    res_s = await _mocked(
        synth_ok,
        {"pc_win_type": lambda a: {"ok": True}},
        lambda: tool_loop.run([{"role": "system", "content": kyara_app.SYSTEM_PROMPT}, {"role": "user", "content": "type Hi"}], max_rounds=1),
    )
    check("08 final response after successful actions", res_s["error"] is None and res_s["reply"] == "Typed Hi successfully.")

    # 13. Provider failure during final response synthesis
    async def synth_fail(msgs, **kw):
        if kw.get("tools") is None:
            return {"reply": None, "error": "503 synthesis failed", "tool_calls": []}
        return {"reply": "", "error": None, "tool_calls": [_tc("t2", "pc_win_type", {"title": "App", "text": "Hi"})]}

    res_sf = await _mocked(
        synth_fail,
        {"pc_win_type": lambda a: {"ok": True}},
        lambda: tool_loop.run([{"role": "system", "content": kyara_app.SYSTEM_PROMPT}, {"role": "user", "content": "type Hi"}], max_rounds=1),
    )
    check("13 provider failure during synthesis falls back cleanly", res_sf["error"] is not None and res_sf["side_effects"] == 1)


async def test_10_11_exact_number_fidelity() -> None:
    typed: list[str] = []
    r = 0

    async def wrong_then_right(msgs, **kw):
        nonlocal r
        r += 1
        if r == 1:
            # Exact regression: 7667393215 corrupted to 762733627 (9 digits)
            return {"reply": "", "error": None, "tool_calls": [_tc("n1", "pc_win_type", {"title": "WhatsApp", "text": "762733627"})]}
        if r == 2:
            return {"reply": "", "error": None, "tool_calls": [_tc("n2", "pc_win_type", {"title": "WhatsApp", "text": "7667393215"})]}
        return {"reply": "Entered 7667393215.", "error": None, "tool_calls": []}

    res = await _mocked(
        wrong_then_right,
        {"pc_win_type": lambda a: (typed.append(str(a.get("text"))), {"ok": True})[1]},
        lambda: tool_loop.run([{"role": "system", "content": kyara_app.SYSTEM_PROMPT}, {"role": "user", "content": "Save WhatsApp number 7667393215 as Agarwal"}]),
    )
    check("10 exact number 7667393215 protected and typed", typed == ["7667393215"] and "7667393215" in str(res["reply"]), f"typed={typed}")
    check("11 incorrect number 762733627 rejected before typing", "762733627" not in typed, f"typed={typed}")


async def test_12_permissions_preserved() -> None:
    check("12 L1 read-only preserved", permissions.decide("pc_screen_understand")["level"] == 1)
    check("12 L2 reversible preserved", permissions.decide("pc_win_type", {"text": "Agarwal"})["level"] == 2)
    check("12 L3 multistep preserved", permissions.decide("pc_api_call")["level"] == 3)
    check("12 L4 send confirmation preserved", permissions.decide("pc_whatsapp_send")["level"] == 4 and permissions.decide("pc_whatsapp_send")["confirmation_required"] is True)
    check("12 L5 destructive confirmation preserved", permissions.decide("pc_file_delete")["level"] == 5 and permissions.decide("pc_file_delete")["confirmation_required"] is True)


async def async_main() -> int:
    await test_1_simple_within_10_rounds()
    await test_2_medium_over_10_rounds()
    await test_3_and_9_and_14_checkpoint_resume_restart()
    await test_4_and_5_failover_and_rpm_isolation()
    await test_6_7_8_13_efficiency_and_synthesis()
    await test_10_11_exact_number_fidelity()
    await test_12_permissions_preserved()
    failed = [c for c in _CHECKS if not c[0]]
    print(f"\nadaptive_execution: {len(_CHECKS) - len(failed)}/{len(_CHECKS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(async_main()))
