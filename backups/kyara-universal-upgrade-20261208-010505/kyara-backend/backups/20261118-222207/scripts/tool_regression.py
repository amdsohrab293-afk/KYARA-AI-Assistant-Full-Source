from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

import nvidia_router as nr
import tool_loop
import tools
from config import settings

RESULTS: list[tuple[str, bool, str]] = []
_real_post = httpx.AsyncClient.post


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}{(' - ' + detail) if detail else ''}")


def response(status: int, body: dict | None = None) -> httpx.Response:
    return httpx.Response(
        status,
        json=body if body is not None else {"error": {"message": f"status {status}"}},
        request=httpx.Request("POST", "https://integrate.api.nvidia.com/v1/chat/completions"),
    )


def tool_body(calls: list[dict], text: str = "") -> dict:
    return {
        "choices": [
            {
                "message": {"role": "assistant", "content": text, "tool_calls": calls},
                "finish_reason": "tool_calls",
            }
        ]
    }


def text_body(text: str) -> dict:
    return {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]}


def call(name: str, args: dict, call_id: str = "call_1") -> dict:
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def make_post(plan: list, seen: list[dict]):
    """plan is a list of responses consumed in order; each entry may be an exception."""

    async def patched(self, url, *args, **kwargs):
        payload = kwargs.get("json") or {}
        seen.append(payload)
        if not plan:
            return response(200, text_body("done"))
        action = plan.pop(0)
        if isinstance(action, Exception):
            raise action
        if isinstance(action, tuple):
            return response(action[0])
        return response(200, action)

    return patched


async def run_loop(plan: list, seen: list[dict], state=None):
    httpx.AsyncClient.post = make_post(plan, seen)
    try:
        return await tool_loop.run([{"role": "user", "content": "do it"}], state=state)
    finally:
        httpx.AsyncClient.post = _real_post


async def test_definitions_reach_model() -> None:
    seen: list[dict] = []
    await run_loop([text_body("hi")], seen)
    sent = seen[0].get("tools") or []
    names = {item["function"]["name"] for item in sent}
    check(
        "1 tool definitions reach model",
        bool(sent) and "pc_battery" in names and seen[0].get("tool_choice") == "auto",
        f"tools={len(sent)}",
    )


async def test_native_parse_and_execute() -> None:
    seen: list[dict] = []
    result = await run_loop([tool_body([call("pc_battery", {})]), text_body("Battery is fine.")], seen)
    check(
        "2 native tool_calls parsed",
        result["tool_calls"] == 1 and result["reply"] == "Battery is fine.",
        f"calls={result['tool_calls']}",
    )
    tool_msgs = [m for m in seen[1]["messages"] if m.get("role") == "tool"]
    check(
        "3 tool executed once and result returned",
        len(tool_msgs) == 1 and tool_msgs[0]["tool_call_id"] == "call_1",
        f"tool_msgs={len(tool_msgs)}",
    )
    check("4 final response after tool", result["reply"] == "Battery is fine." and result["error"] is None, "")


async def test_multiple_tools() -> None:
    seen: list[dict] = []
    calls = [call("pc_battery", {}, "call_a"), call("pc_ip", {}, "call_b")]
    result = await run_loop([tool_body(calls), text_body("Both done.")], seen)
    ids = [m["tool_call_id"] for m in seen[1]["messages"] if m.get("role") == "tool"]
    check(
        "5 multiple tools execute",
        result["tool_calls"] == 2 and ids == ["call_a", "call_b"],
        f"ids={ids}",
    )


async def test_sequential_rounds() -> None:
    seen: list[dict] = []
    plan = [
        tool_body([call("pc_battery", {}, "c1")]),
        tool_body([call("pc_ip", {}, "c2")]),
        text_body("Finished."),
    ]
    result = await run_loop(plan, seen)
    check(
        "6 sequential rounds",
        result["reply"] == "Finished." and result["rounds"] == 3 and result["tool_calls"] == 2,
        f"rounds={result['rounds']}",
    )


async def test_stream_chunks() -> None:
    chunks = [
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "pc_battery", "arguments": '{"a"'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": ": 1}"}}]}}]},
    ]
    assembled: dict[int, dict] = {}
    for chunk in chunks:
        for item in (chunk["choices"][0]["delta"].get("tool_calls") or []):
            slot = assembled.setdefault(item["index"], {"id": "", "name": "", "arguments": ""})
            if item.get("id"):
                slot["id"] = item["id"]
            function = item.get("function") or {}
            if function.get("name"):
                slot["name"] = function["name"]
            slot["arguments"] += function.get("arguments") or ""
    rebuilt = assembled[0]
    parsed, problem = tools.parse_arguments(rebuilt["arguments"])
    check(
        "7 streaming tool-call chunks reconstruct",
        rebuilt["id"] == "c1" and rebuilt["name"] == "pc_battery" and parsed == {"a": 1} and not problem,
        f"args={parsed}",
    )


async def test_invalid_json() -> None:
    bad = {"id": "c1", "type": "function", "function": {"name": "pc_battery", "arguments": "{not json"}}
    seen: list[dict] = []
    result = await run_loop([tool_body([bad]), text_body("Recovered.")], seen)
    tool_msgs = [m for m in seen[1]["messages"] if m.get("role") == "tool"]
    check(
        "8 invalid JSON handled safely",
        result["error"] is None and tool_msgs and "invalid JSON" in tool_msgs[0]["content"],
        f"content={tool_msgs[0]['content'][:40] if tool_msgs else ''}",
    )


async def test_unknown_tool() -> None:
    seen: list[dict] = []
    await run_loop([tool_body([call("pc_rm_rf", {})]), text_body("ok")], seen)
    tool_msgs = [m for m in seen[1]["messages"] if m.get("role") == "tool"]
    check(
        "9 unknown tool rejected",
        tool_msgs and "unknown tool" in tool_msgs[0]["content"],
        f"content={tool_msgs[0]['content'][:40] if tool_msgs else ''}",
    )


async def test_permission() -> None:
    seen: list[dict] = []
    await run_loop([tool_body([call("pc_open_app", {"args": ["open", "notepad"]})]), text_body("ok")], seen)
    tool_msgs = [m for m in seen[1]["messages"] if m.get("role") == "tool"]
    blocked = tool_msgs and "requires approval" in tool_msgs[0]["content"]
    check(
        "10 permission enforced for side effects",
        bool(blocked) and settings.tools_allow_side_effects is False,
        f"allow={settings.tools_allow_side_effects}",
    )


async def test_dedupe() -> None:
    state = tools.ExecutionState()
    first = await state.run("c1", "pc_battery", {})
    second = await state.run("c1", "pc_battery", {})
    check(
        "11 duplicate side effect prevented",
        first.content == second.content and len(state.executed) == 1,
        f"executed={len(state.executed)}",
    )


async def test_call_ids() -> None:
    seen: list[dict] = []
    await run_loop([tool_body([call("pc_battery", {}, "xyz-789")]), text_body("ok")], seen)
    assistant = [m for m in seen[1]["messages"] if m.get("role") == "assistant"][0]
    tool_msg = [m for m in seen[1]["messages"] if m.get("role") == "tool"][0]
    check(
        "12 tool-call ids preserved",
        assistant["tool_calls"][0]["id"] == "xyz-789" and tool_msg["tool_call_id"] == "xyz-789",
        "",
    )


async def test_failover_preserves_context() -> None:
    seen: list[dict] = []
    httpx.AsyncClient.post = make_post([(503,), text_body("Served by backup.")], seen)
    try:
        result = await tool_loop.run([{"role": "user", "content": "hi"}])
    finally:
        httpx.AsyncClient.post = _real_post
    check(
        "13 failover preserves tool context",
        result["reply"] == "Served by backup." and bool(seen[1].get("tools")),
        f"tools={len(seen[1].get('tools') or [])}",
    )


async def test_failure_after_execution() -> None:
    state = tools.ExecutionState()
    seen: list[dict] = []
    plan = [tool_body([call("pc_battery", {}, "c1")]), (503,), text_body("Reused result.")]
    result = await run_loop(plan, seen, state=state)
    tool_msgs = [m for m in seen[2]["messages"] if m.get("role") == "tool"]
    check(
        "14 provider failure after execution does not repeat",
        result["reply"] == "Reused result." and len(state.executed) == 1 and len(tool_msgs) == 1,
        f"executed={len(state.executed)}",
    )


async def test_round_limit() -> None:
    seen: list[dict] = []
    plan = [tool_body([call("pc_battery", {}, f"c{i}")]) for i in range(6)]
    result = await run_loop(plan, seen)
    check(
        "15 round limit stops safely",
        result["error"] is not None and "limit" in str(result["error"]),
        f"error={result['error']}",
    )


async def main() -> int:
    await test_definitions_reach_model()
    await test_native_parse_and_execute()
    await test_multiple_tools()
    await test_sequential_rounds()
    await test_stream_chunks()
    await test_invalid_json()
    await test_unknown_tool()
    await test_permission()
    await test_dedupe()
    await test_call_ids()
    await test_failover_preserves_context()
    await test_failure_after_execution()
    await test_round_limit()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n{passed}/{total} tool-calling checks passed")
    Path(__file__).resolve().parent.joinpath("tool_regression_result.json").write_text(
        json.dumps([{"name": n, "pass": ok, "detail": d} for n, ok, d in RESULTS], indent=2),
        encoding="utf-8",
    )
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
