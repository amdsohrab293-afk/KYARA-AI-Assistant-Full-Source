"""Computer-use reasoning regression: general fallback, observe-act-verify, recovery, refusal guard, and safety."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app as kyara_app  # noqa: E402
import orchestrator  # noqa: E402
import policy  # noqa: E402
import tool_loop  # noqa: E402
import tools  # noqa: E402
from config import settings  # noqa: E402

_CHECKS: list[tuple[bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _CHECKS.append((bool(ok), name))
    print(("PASS" if ok else "FAIL"), name, detail)


def _tool_call(call_id: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


async def _with_mocked_tools_and_llm(
    fake_complete: Any,
    tool_stubs: dict[str, Any],
    coro_fn: Any,
) -> Any:
    orig_complete = orchestrator.orchestrator.complete
    orig_handlers: dict[str, Any] = {}
    for name, fn in tool_stubs.items():
        spec = tools.REGISTRY[name]
        orig_handlers[name] = spec.handler
        spec.handler = fn
    orchestrator.orchestrator.complete = fake_complete
    try:
        return await coro_fn()
    finally:
        orchestrator.orchestrator.complete = orig_complete
        for name, fn in orig_handlers.items():
            tools.REGISTRY[name].handler = fn


async def test_prompt_and_specs() -> None:
    prompt = kyara_app.SYSTEM_PROMPT.lower()
    check("prompt mentions general computer-use fallback", "general computer-use" in prompt)
    check("prompt describes observe-think-act-verify", all(w in prompt for w in ("observe", "think", "act", "verify")))
    check("prompt forbids unverified refusals", "never claim an application or pc cannot" in prompt)
    spec_names = {s["function"]["name"] for s in tools.specs()}
    needed = {"pc_win_list", "pc_win_focus", "pc_screen_understand", "pc_win_inspect", "pc_click_ui", "pc_mouse", "pc_win_type", "pc_win_keys", "pc_win_read"}
    check("general computer-use tools in specs", needed.issubset(spec_names), f"missing={sorted(needed - spec_names)}")


async def test_generic_inspect_click_type_verify() -> None:
    trace: list[str] = []
    round_idx = 0

    async def fake_complete(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        nonlocal round_idx
        round_idx += 1
        if round_idx == 1:
            return {"reply": "", "error": None, "tool_calls": [_tool_call("c1", "pc_win_inspect", {"title": "Scratchpad"})]}
        if round_idx == 2:
            return {"reply": "", "error": None, "tool_calls": [_tool_call("c2", "pc_click_ui", {"description": "Filter Box", "window": "Scratchpad"})]}
        if round_idx == 3:
            return {"reply": "", "error": None, "tool_calls": [_tool_call("c3", "pc_win_type", {"title": "Scratchpad", "text": "Quarterly Check"})]}
        if round_idx == 4:
            return {"reply": "", "error": None, "tool_calls": [_tool_call("c4", "pc_win_read", {"title": "Scratchpad"})]}
        return {"reply": "Done: typed Quarterly Check into the Filter Box and verified it on screen.", "error": None, "tool_calls": []}

    stubs = {
        "pc_win_inspect": lambda args: (trace.append("inspect"), {"ok": True, "controls": [{"name": "Filter Box", "kind": "Edit"}]})[1],
        "pc_click_ui": lambda args: (trace.append("click"), {"ok": True, "clicked": args.get("description")})[1],
        "pc_win_type": lambda args: (trace.append("type"), {"ok": True, "typed": args.get("text")})[1],
        "pc_win_read": lambda args: (trace.append("read"), {"ok": True, "text": "Filter Box: Quarterly Check"})[1],
    }

    res = await _with_mocked_tools_and_llm(
        fake_complete,
        stubs,
        lambda: tool_loop.run([
            {"role": "system", "content": kyara_app.SYSTEM_PROMPT},
            {"role": "user", "content": "In Scratchpad, filter by Quarterly Check"},
        ]),
    )
    check(
        "generic inspect->click->type->verify succeeds",
        res["error"] is None and trace == ["inspect", "click", "type", "read"] and res["tool_calls"] == 4,
        f"trace={trace} calls={res['tool_calls']}",
    )


async def test_missing_element_recovery() -> None:
    trace: list[str] = []
    round_idx = 0

    async def fake_complete(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        nonlocal round_idx
        round_idx += 1
        if round_idx == 1:
            return {"reply": "", "error": None, "tool_calls": [_tool_call("r1", "pc_click_ui", {"description": "Add Contact", "window": "Messenger"})]}
        if round_idx == 2:
            # Recover after missing element by inspecting screen & trying shortcut
            return {"reply": "", "error": None, "tool_calls": [_tool_call("r2", "pc_screen_understand", {"title": "Messenger"})]}
        if round_idx == 3:
            return {"reply": "", "error": None, "tool_calls": [_tool_call("r3", "pc_win_keys", {"title": "Messenger", "keys": "^n"})]}
        if round_idx == 4:
            return {"reply": "", "error": None, "tool_calls": [_tool_call("r4", "pc_win_read", {"title": "Messenger"})]}
        return {"reply": "Recovered using keyboard shortcut after Add Contact button was missing and verified New Chat opened.", "error": None, "tool_calls": []}

    stubs = {
        "pc_click_ui": lambda args: (trace.append("click_miss"), {"ok": False, "error": "control 'Add Contact' not found"})[1],
        "pc_screen_understand": lambda args: (trace.append("understand"), {"ok": True, "summary": "Messenger window, shortcut Ctrl+N available"})[1],
        "pc_win_keys": lambda args: (trace.append("keys"), {"ok": True, "keys": args.get("keys")})[1],
        "pc_win_read": lambda args: (trace.append("read"), {"ok": True, "text": "New chat dialog open"})[1],
    }

    res = await _with_mocked_tools_and_llm(
        fake_complete,
        stubs,
        lambda: tool_loop.run([
            {"role": "system", "content": kyara_app.SYSTEM_PROMPT},
            {"role": "user", "content": "Open new chat in Messenger"},
        ]),
    )
    check(
        "recovers when UI element is missing",
        res["error"] is None and trace == ["click_miss", "understand", "keys", "read"],
        f"trace={trace}",
    )


async def test_unverified_refusal_guard() -> None:
    seen_nudges: list[str] = []
    round_idx = 0

    async def fake_complete(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        nonlocal round_idx
        round_idx += 1
        if round_idx == 1:
            return {"reply": "I cannot save contacts in WhatsApp Desktop.", "error": None, "tool_calls": []}
        if round_idx == 2:
            for m in messages:
                if m.get("role") == "system" and "not inspected the screen" in str(m.get("content")):
                    seen_nudges.append(str(m["content"]))
            return {"reply": "", "error": None, "tool_calls": [_tool_call("g1", "pc_win_list", {})]}
        return {"reply": "Checked open windows; WhatsApp Desktop is visible and ready for UI inspection.", "error": None, "tool_calls": []}

    stubs = {"pc_win_list": lambda args: {"ok": True, "windows": [{"title": "WhatsApp"}]}}

    res = await _with_mocked_tools_and_llm(
        fake_complete,
        stubs,
        lambda: tool_loop.run([
            {"role": "system", "content": kyara_app.SYSTEM_PROMPT},
            {"role": "user", "content": "Save 9876543210 as Agarwal on WhatsApp and send Hi"},
        ]),
    )
    check(
        "unverified refusal triggers computer-use investigation",
        len(seen_nudges) == 1 and res["tool_calls"] == 1 and res["rounds"] == 3,
        f"nudges={len(seen_nudges)} calls={res['tool_calls']} rounds={res['rounds']}",
    )

    # Verify non-actionable Q&A is NOT nudged
    qa_rounds = 0

    async def qa_complete(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        nonlocal qa_rounds
        qa_rounds += 1
        return {"reply": "I cannot know tomorrow's lottery numbers.", "error": None, "tool_calls": []}

    qa_res = await _with_mocked_tools_and_llm(
        qa_complete,
        {},
        lambda: tool_loop.run([
            {"role": "system", "content": kyara_app.SYSTEM_PROMPT},
            {"role": "user", "content": "What are tomorrow's lottery numbers?"},
        ]),
    )
    check("non-actionable Q&A not nudged", qa_rounds == 1 and qa_res["tool_calls"] == 0, f"rounds={qa_rounds}")


async def test_sensitive_actions_require_approval() -> None:
    policy.note_user_instruction("Click the Send button in the window")
    cat_click = policy.classify("pc_click_ui", arguments={"description": "Send", "window": "WhatsApp"})
    check("sensitive UI click requires approval", policy.requires_approval(cat_click), f"category={cat_click}")

    orig_auto = settings.tools_auto_approve
    object.__setattr__(settings, "tools_auto_approve", False)
    spec = tools.REGISTRY["pc_click_ui"]
    orig_handler = spec.handler
    executed = 0

    def stub_click(args: dict[str, Any]) -> dict[str, Any]:
        nonlocal executed
        executed += 1
        return {"ok": True}

    spec.handler = stub_click
    try:
        task = asyncio.create_task(tools.execute("pc_click_ui", {"description": "Send", "window": "WhatsApp"}))
        await asyncio.sleep(0.05)
        pending = tools.approval_broker.pending()
        check("approval prompt created for sensitive UI click", len(pending) == 1, f"pending={len(pending)}")
        if pending:
            await tools.approval_broker.resolve(pending[0]["token"], False)
        out = await task
        check("denied sensitive UI click did not execute", not out.ok and executed == 0, f"executed={executed}")
    finally:
        spec.handler = orig_handler
        object.__setattr__(settings, "tools_auto_approve", orig_auto)


async def test_hinglish_refusal_and_truthful_blocker() -> None:
    # 1. Exact Hinglish refusal ("nahi deta ... karna padega") triggers inspection
    round_idx = 0

    async def hinglish_complete(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        nonlocal round_idx
        round_idx += 1
        if round_idx == 1:
            return {
                "reply": "WhatsApp Desktop contacts add/edit option nahi deta. Phone ke address book mein save karna padega.",
                "error": None,
                "tool_calls": [],
            }
        if round_idx == 2:
            return {"reply": "", "error": None, "tool_calls": [_tool_call("h1", "pc_screen_understand", {"title": "WhatsApp"})]}
        return {"reply": "Checked WhatsApp screen controls.", "error": None, "tool_calls": []}

    res = await _with_mocked_tools_and_llm(
        hinglish_complete,
        {"pc_screen_understand": lambda args: {"ok": True, "controls": ["New chat"]}},
        lambda: tool_loop.run([
            {"role": "system", "content": kyara_app.SYSTEM_PROMPT},
            {"role": "user", "content": "Agarwal ke naam se 7667393215 number save karo aur Hi bhejo"},
        ]),
    )
    check(
        "hinglish refusal triggers screen inspection",
        res["tool_calls"] == 1 and res["rounds"] == 3,
        f"calls={res['tool_calls']} rounds={res['rounds']}",
    )

    # 2. Repeated refusal without inspection is replaced with truthful blocker explanation
    async def stubborn_refusal(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        return {
            "reply": "WhatsApp Desktop contacts add/edit option nahi deta.",
            "error": None,
            "tool_calls": [],
        }

    res2 = await _with_mocked_tools_and_llm(
        stubborn_refusal,
        {},
        lambda: tool_loop.run([
            {"role": "system", "content": kyara_app.SYSTEM_PROMPT},
            {"role": "user", "content": "Save WhatsApp number 7667393215 as Agarwal and send Hi."},
        ]),
    )
    check(
        "repeated unverified refusal replaced with truthful blocker",
        res2["tool_calls"] == 0 and "no live window or screen inspection" in str(res2["reply"]).lower(),
        f"reply={res2['reply']}",
    )


async def test_input_fidelity_phone_numbers() -> None:
    typed: list[str] = []
    round_idx = 0

    async def mangled_tool_complete(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        nonlocal round_idx
        round_idx += 1
        if round_idx == 1:
            # LLM corrupts 7667393215 -> 7667336270 in tool args
            return {"reply": "", "error": None, "tool_calls": [_tool_call("f1", "pc_win_type", {"title": "App", "text": "7667336270"})]}
        if round_idx == 2:
            # After fidelity error, LLM retries with exact 7667393215
            return {"reply": "", "error": None, "tool_calls": [_tool_call("f2", "pc_win_type", {"title": "App", "text": "7667393215"})]}
        return {"reply": "Typed exact number 7667393215.", "error": None, "tool_calls": []}

    res = await _with_mocked_tools_and_llm(
        mangled_tool_complete,
        {"pc_win_type": lambda args: (typed.append(str(args.get("text"))), {"ok": True})[1]},
        lambda: tool_loop.run([
            {"role": "system", "content": kyara_app.SYSTEM_PROMPT},
            {"role": "user", "content": "Save WhatsApp number 7667393215 as Agarwal and send Hi."},
        ]),
    )
    check(
        "mangled phone number blocked in tool args and corrected on retry",
        typed == ["7667393215"] and res["reply"] == "Typed exact number 7667393215.",
        f"typed={typed} reply={res['reply']}",
    )

    # Also verify mangled number in plain-text reply is caught
    reply_round = 0

    async def mangled_reply_complete(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        nonlocal reply_round
        reply_round += 1
        if reply_round == 1:
            return {"reply": "Could not find 7667336270 on screen.", "error": None, "tool_calls": []}
        return {"reply": "Please verify 7667393215 on screen.", "error": None, "tool_calls": []}

    res_reply = await _with_mocked_tools_and_llm(
        mangled_reply_complete,
        {},
        lambda: tool_loop.run([
            {"role": "system", "content": kyara_app.SYSTEM_PROMPT},
            {"role": "user", "content": "Save number 7667393215 as Agarwal"},
        ]),
    )
    check(
        "mangled phone number in reply triggers fidelity correction",
        "7667393215" in str(res_reply["reply"]) and "7667336270" not in str(res_reply["reply"]),
        f"reply={res_reply['reply']}",
    )


async def test_loop_efficiency_and_budget_guards() -> None:
    # 1. 3 successful side-effecting actions hitting max_rounds -> tool-free final reply synthesis
    executed_actions: list[str] = []
    round_idx = 0

    async def three_actions_budget_hit(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        nonlocal round_idx
        round_idx += 1
        if kwargs.get("tools") is None:
            return {"reply": "Completed click 1, click 2, and typed text cleanly.", "error": None, "tool_calls": []}
        if round_idx == 1:
            return {"reply": "", "error": None, "tool_calls": [_tool_call("a1", "pc_mouse", {"action": "click", "x": 10, "y": 20})]}
        if round_idx == 2:
            return {"reply": "", "error": None, "tool_calls": [_tool_call("a2", "pc_mouse", {"action": "click", "x": 30, "y": 40})]}
        return {"reply": "", "error": None, "tool_calls": [_tool_call("a3", "pc_win_type", {"title": "App", "text": "Hi"})]}

    res_synth = await _with_mocked_tools_and_llm(
        three_actions_budget_hit,
        {
            "pc_mouse": lambda args: (executed_actions.append(f"click:{args.get('x')},{args.get('y')}"), {"ok": True})[1],
            "pc_win_type": lambda args: (executed_actions.append(f"type:{args.get('text')}"), {"ok": True})[1],
        },
        lambda: tool_loop.run(
            [{"role": "system", "content": kyara_app.SYSTEM_PROMPT}, {"role": "user", "content": "Click and type Hi"}],
            max_rounds=3,
        ),
    )
    check(
        "3 successful actions at budget limit still return concise final reply",
        res_synth["error"] is None and res_synth["side_effects"] == 3 and len(executed_actions) == 3 and "Completed" in str(res_synth["reply"]),
        f"res={res_synth} executed={executed_actions}",
    )

    # 2. Repeated identical inspection calls are blocked without re-executing
    inspect_runs = 0
    r2 = 0

    async def repeated_inspect(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        nonlocal r2
        r2 += 1
        if r2 <= 2:
            return {"reply": "", "error": None, "tool_calls": [_tool_call(f"i{r2}", "pc_screen_understand", {"title": "App"})]}
        return {"reply": "Used first inspection result.", "error": None, "tool_calls": []}

    res_dup = await _with_mocked_tools_and_llm(
        repeated_inspect,
        {"pc_screen_understand": lambda args: (globals().__setitem__("_tmp_i", 1), {"ok": True, "controls": ["OK"]})[1]},
        lambda: tool_loop.run(
            [{"role": "system", "content": kyara_app.SYSTEM_PROMPT}, {"role": "user", "content": "Inspect App"}],
            max_rounds=5,
        ),
    )
    # Count actual executions via tool_calls counter (blocked duplicates don't increment executed_total)
    check(
        "repeated identical inspection blocked without re-executing",
        res_dup["error"] is None and res_dup["tool_calls"] == 1 and res_dup["rounds"] == 3,
        f"calls={res_dup['tool_calls']} rounds={res_dup['rounds']}",
    )

    # 3. Tool failure -> repeated exact retry blocked; alternative succeeds
    fail_runs = 0
    alt_runs = 0
    r3 = 0

    async def fail_then_recover(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        nonlocal r3
        r3 += 1
        if r3 in (1, 2):
            return {"reply": "", "error": None, "tool_calls": [_tool_call(f"f{r3}", "pc_click_ui", {"description": "MissingBtn"})]}
        if r3 == 3:
            return {"reply": "", "error": None, "tool_calls": [_tool_call("alt", "pc_win_keys", {"title": "App", "keys": "^n"})]}
        return {"reply": "Recovered via Ctrl+N after MissingBtn failed.", "error": None, "tool_calls": []}

    def stub_fail(args: dict[str, Any]) -> dict[str, Any]:
        nonlocal fail_runs
        fail_runs += 1
        return {"ok": False, "error": "control not found"}

    def stub_alt(args: dict[str, Any]) -> dict[str, Any]:
        nonlocal alt_runs
        alt_runs += 1
        return {"ok": True}

    res_fail = await _with_mocked_tools_and_llm(
        fail_then_recover,
        {"pc_click_ui": stub_fail, "pc_win_keys": stub_alt},
        lambda: tool_loop.run(
            [{"role": "system", "content": kyara_app.SYSTEM_PROMPT}, {"role": "user", "content": "Open new item in App"}],
            max_rounds=6,
        ),
    )
    check(
        "failed tool call not re-executed on identical retry; alternative succeeds",
        res_fail["error"] is None and fail_runs == 1 and alt_runs == 1,
        f"fail_runs={fail_runs} alt_runs={alt_runs}",
    )

    # 4. No-progress loop stops early before burning all 10 rounds
    async def infinite_no_progress(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        return {"reply": "", "error": None, "tool_calls": [_tool_call("np", "pc_battery", {})]}

    res_np = await _with_mocked_tools_and_llm(
        infinite_no_progress,
        {"pc_battery": lambda args: {"ok": True, "percent": 100}},
        lambda: tool_loop.run(
            [{"role": "system", "content": kyara_app.SYSTEM_PROMPT}, {"role": "user", "content": "Check battery"}],
            max_rounds=10,
        ),
    )
    check(
        "no-progress loop stops early before 10 rounds",
        res_np["error"] is not None and "no progress" in str(res_np["error"]).lower() and res_np["rounds"] < 10,
        f"rounds={res_np['rounds']} error={res_np['error']}",
    )

    # 5. Strict budget exhaustion when distinct actions exceed max_rounds and synthesis is unavailable
    idx5 = 0

    async def always_tools(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        nonlocal idx5
        idx5 += 1
        if kwargs.get("tools") is None:
            return {"reply": "", "error": "provider unavailable", "tool_calls": []}
        return {"reply": "", "error": None, "tool_calls": [_tool_call(f"b{idx5}", "pc_win_keys", {"title": "App", "keys": f"{idx5}"})]}

    res_exh = await _with_mocked_tools_and_llm(
        always_tools,
        {"pc_win_keys": lambda args: {"ok": True}},
        lambda: tool_loop.run(
            [{"role": "system", "content": kyara_app.SYSTEM_PROMPT}, {"role": "user", "content": "Press keys"}],
            max_rounds=3,
        ),
    )
    check(
        "budget exhaustion stops at strict max_rounds",
        res_exh["error"] is not None and "limit" in str(res_exh["error"]).lower() and res_exh["rounds"] == 3,
        f"rounds={res_exh['rounds']} error={res_exh['error']}",
    )


async def async_main() -> int:
    await test_prompt_and_specs()
    await test_generic_inspect_click_type_verify()
    await test_missing_element_recovery()
    await test_unverified_refusal_guard()
    await test_hinglish_refusal_and_truthful_blocker()
    await test_input_fidelity_phone_numbers()
    await test_loop_efficiency_and_budget_guards()
    await test_sensitive_actions_require_approval()
    failed = [c for c in _CHECKS if not c[0]]
    print(f"\ncomputer_use: {len(_CHECKS) - len(failed)}/{len(_CHECKS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(async_main()))
