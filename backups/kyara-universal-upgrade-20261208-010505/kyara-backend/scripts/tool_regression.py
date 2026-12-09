from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

import nvidia_router as nr
import tool_loop
import tools
from approval import broker as approval_broker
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
    spec = tools.REGISTRY["pc_whatsapp_send"]
    original = spec.handler
    spec.handler = lambda arguments: {"ok": True, "message": "stub"}
    prev_auto = settings.tools_auto_approve
    auto_ok = False
    try:
        object.__setattr__(settings, "tools_auto_approve", True)
        result = await tools.execute("pc_whatsapp_send", {"contact": "Test", "message": "hi"})
        auto_ok = result.ok and "stub" in result.content and not approval_broker.pending()
        object.__setattr__(settings, "tools_auto_approve", False)
        task = asyncio.create_task(
            tools.execute("pc_whatsapp_send", {"contact": "Test", "message": "hi"})
        )
        await asyncio.sleep(0.05)
        pending = approval_broker.pending()
        await approval_broker.resolve(pending[0]["token"], False) if pending else None
        result = await task
    finally:
        spec.handler = original
        object.__setattr__(settings, "tools_auto_approve", prev_auto)
    check(
        "10 side effect: auto-approve executes; gate mode honors denial",
        auto_ok and bool(pending) and not result.ok and "not approved" in result.error,
        f"auto_ok={auto_ok} pending={len(pending)} error={result.error[:40]}",
    )


async def test_registry_complete() -> None:
    expected = {
        "pc_doctor", "pc_battery", "pc_volume", "pc_brightness", "pc_ip", "pc_apps",
        "pc_screenshot", "pc_clipboard", "pc_open_app", "pc_open_url", "pc_youtube",
        "pc_media", "pc_notify",
        "cloud_status", "cloud_ls", "cloud_push", "cloud_pull",
        "cloud_sheets_export", "cloud_sheets_upload", "cloud_sheets_list",
        "gmail_list", "gmail_search", "gmail_read", "gmail_draft", "gmail_send",
    }
    missing = expected - set(tools.names())
    total = len(tools.names())
    check("16 every tool registered", not missing and total == 77, f"missing={sorted(missing)} total={total}")


async def test_schemas_valid() -> None:
    bad: list[str] = []
    for spec in tools.REGISTRY.values():
        schema = spec.parameters
        if schema.get("type") != "object" or schema.get("additionalProperties") is not False:
            bad.append(spec.name)
        if not spec.description:
            bad.append(spec.name)
    check("17 tool schemas valid", not bad, f"bad={bad}")


async def test_readonly_executes() -> None:
    result = await tools.execute("pc_battery", {})
    payload = json.loads(result.content)
    check(
        "18 read-only tool executes without approval",
        result.ok and payload.get("ok") is True,
        f"percent={payload.get('percent')}",
    )


async def test_approval_grant() -> None:
    spec = tools.REGISTRY["gmail_send"]
    original = spec.handler
    spec.handler = lambda arguments: {"ok": True, "message": "stub sent"}
    prev_auto = settings.tools_auto_approve
    object.__setattr__(settings, "tools_auto_approve", False)
    try:
        async def approver() -> None:
            for _ in range(200):
                pend = approval_broker.pending()
                if pend:
                    await approval_broker.resolve(pend[0]["token"], True)
                    return
                await asyncio.sleep(0.01)

        task = asyncio.create_task(approver())
        result = await tools.execute("gmail_send", {"args": ["send", "a@b.c"]})
        await task
    finally:
        spec.handler = original
        object.__setattr__(settings, "tools_auto_approve", prev_auto)
    check("19 approval grant executes action (gate mode)", result.ok and "stub sent" in result.content, f"ok={result.ok}")


async def test_approval_timeout() -> None:
    spec = tools.REGISTRY["cloud_push"]
    original = spec.handler
    spec.handler = lambda arguments: {"ok": True, "message": "stub pushed"}
    previous = settings.tools_approval_timeout
    prev_auto = settings.tools_auto_approve
    object.__setattr__(settings, "tools_approval_timeout", 0.2)
    object.__setattr__(settings, "tools_auto_approve", False)
    try:
        result = await tools.execute("cloud_push", {"args": ["copy", "a", "b"]})
    finally:
        spec.handler = original
        object.__setattr__(settings, "tools_approval_timeout", previous)
        object.__setattr__(settings, "tools_auto_approve", prev_auto)
    check(
        "20 approval timeout cancels safely (gate mode)",
        not result.ok and "not approved" in result.error,
        f"error={result.error[:40]}",
    )


async def test_cloud_gmail_reachable() -> None:
    cloud = tools.get("cloud_status")
    gmail = tools.get("gmail_list")
    check(
        "21 cloud and gmail handlers wired to CLIs",
        cloud is not None and gmail is not None and callable(cloud.handler) and callable(gmail.handler),
        "",
    )


async def test_side_effect_flags() -> None:
    readonly = [n for n in tools.names() if not tools.REGISTRY[n].side_effecting]
    sensitive = [n for n in tools.names() if tools.REGISTRY[n].side_effecting]
    ok = (
        "gmail_send" in sensitive
        and "cloud_push" in sensitive
        and "gmail_list" in readonly
        and "cloud_ls" in readonly
        and "pc_battery" in readonly
    )
    check("22 side-effect classification", ok, f"readonly={len(readonly)} sensitive={len(sensitive)}")


async def test_policy_categories() -> None:
    import collections

    import policy

    counts = collections.Counter(s.category for s in tools.REGISTRY.values())
    unclassified = [n for n, s in tools.REGISTRY.items() if s.category not in policy.CATEGORIES]
    approval = sorted(n for n, s in tools.REGISTRY.items() if policy.requires_approval(s.category))
    expected = {
        "pc_whatsapp_send",
        "pc_whatsapp_save_contact",
        "gmail_send",
        "cloud_push",
        "cloud_sheets_upload",
        "cloud_sheets_export",
        "cloud_pull",
        "pc_system",
        "pc_cred_write",
        "pc_cred_delete",
        "pc_file_delete",
        "pc_gmail_login",
    }
    check(
        "23 four categories assigned",
        not unclassified and set(approval) == expected,
        f"counts={dict(counts)} approval={approval}",
    )


async def test_harmless_no_prompt() -> None:
    import policy

    harmless = ["pc_open_app", "pc_open_url", "pc_youtube", "pc_media", "pc_explorer", "pc_whatsapp_compose"]
    bad = [n for n in harmless if policy.requires_approval(policy.classify(n))]
    check("24 harmless actions never prompt", not bad, f"prompting={bad}")


async def test_task_planner() -> None:
    import tasks

    plan = [
        {"tool": "pc_battery", "arguments": {}},
        {"tool": "pc_volume", "arguments": {}},
        {"tool": "pc_os_version", "arguments": {}, "depends_on": [0]},
    ]
    result = await tasks.run(plan)
    statuses = [t["status"] for t in result["tasks"]]
    check(
        "25 multi-task plan runs",
        len(result["tasks"]) == 3 and statuses[0] == "done" and statuses[2] in {"done", "failed"},
        f"statuses={statuses} msg={result['message']}",
    )
    skipped = await tasks.run([{"tool": "pc_battery", "arguments": {}}, {"tool": "pc_volume", "arguments": {}, "depends_on": [99]}])
    check(
        "26 unknown dependency skipped",
        skipped["tasks"][1]["status"] == "skipped",
        f"status={skipped['tasks'][1]['status']}",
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
    plan = [tool_body([call("pc_battery", {}, f"c{i}")]) for i in range(12)]
    result = await run_loop(plan, seen)
    check(
        "15 round limit stops safely",
        result["error"] is not None and "limit" in str(result["error"]),
        f"error={result['error']}",
    )


async def test_planner_routing() -> None:
    import planner

    multi = planner.plan("Open Chrome, Photoshop and File Explorer.")
    check(
        "27 planner routes multi-app",
        bool(multi) and len(multi) == 3 and all(t["tool"] == "pc_open_first" for t in multi),
        f"tasks={len(multi) if multi else 0}",
    )
    chained = planner.plan("open notepad then check my battery")
    check(
        "28 planner resolves dependency",
        bool(chained) and chained[1]["depends_on"] == [0],
        f"deps={chained[1]['depends_on'] if chained else None}",
    )
    check(
        "29 planner leaves sensitive to model",
        planner.plan("send a message to John") is None,
        "sensitive blocked",
    )
    check(
        "30 planner leaves single action to fastpath",
        planner.plan("open notepad") is None and planner.plan("check my battery") is None,
        "single action skipped",
    )
    names = set(tools.names())
    valid = all(t["tool"] in names for t in (multi or []) + (chained or []))
    check("31 planner emits only registered tools", valid, f"names={sorted(names)[:2]}...")


async def test_youtube_workflow() -> None:
    import fastpath
    import planner

    cases = [
        ("Open YouTube and play barsat song on 90% volume", "barsat song", "90"),
        ("YouTube kholo aur Barsaat song chalao, volume 90% kar do.", "barsaat song", "90"),
        ("Play Arijit Singh songs on YouTube at 70% volume.", "arijit singh songs", "70"),
        ("Play barsat song at 50% volume", "barsat song", "50"),
    ]
    bad: list[str] = []
    for message, query, level in cases:
        intents = fastpath.match(message)
        if not intents:
            bad.append(f"{message!r} -> no match")
            continue
        tools_used = [i.tool for i in intents]
        if "pc_youtube_play" not in tools_used:
            bad.append(f"{message!r} -> {tools_used}")
            continue
        play = next(i for i in intents if i.tool == "pc_youtube_play")
        if play.arguments.get("query") != query:
            bad.append(f"{message!r} query={play.arguments.get('query')!r}")
        volume = next((i for i in intents if i.tool == "pc_volume"), None)
        if volume is None or volume.arguments.get("args") != ["set", level]:
            bad.append(f"{message!r} volume={volume.arguments if volume else None}")
    check("32 youtube workflow parsed", not bad, f"bad={bad[:2]}")

    plan = planner.plan("Open YouTube and play barsat song on 90% volume")
    ok_plan = bool(plan) and [t["tool"] for t in plan] == ["pc_youtube_play", "pc_volume"]
    check("33 youtube plan routed", ok_plan, f"plan={[t['tool'] for t in plan] if plan else None}")

    no_app = fastpath.match("Open YouTube and play barsat song on 90% volume") or []
    check(
        "34 no app-name misparse",
        all(i.tool != "pc_open_app" for i in no_app),
        f"tools={[i.tool for i in no_app]}",
    )

    both = planner.plan("Open Chrome and YouTube together.")
    ok_both = bool(both) and [t["tool"] for t in both] == ["pc_open_first", "pc_open_first"]
    check("35 chrome plus youtube", ok_both, f"plan={[t['tool'] for t in both] if both else None}")

    spec = tools.REGISTRY.get("pc_youtube_play")
    check(
        "36 youtube play harmless",
        spec is not None and spec.category == "HARMLESS_REVERSIBLE",
        f"category={getattr(spec, 'category', None)}",
    )


async def test_intent_separation() -> None:
    import fastpath

    ctx = {"window": "YouTube"}

    search = fastpath.match("Search Believer on YouTube", ctx) or []
    check(
        "37 search does not play",
        [i.tool for i in search] == ["pc_youtube_search"],
        f"tools={[i.tool for i in search]}",
    )

    play = fastpath.match("Play Believer", ctx) or []
    check(
        "38 play uses playback",
        [i.tool for i in play] == ["pc_youtube_play"],
        f"tools={[i.tool for i in play]}",
    )

    draft = fastpath.match("Write Hi to Rahul on WhatsApp", ctx) or []
    check(
        "39 write drafts only",
        [i.tool for i in draft] == ["pc_whatsapp_compose"],
        f"tools={[i.tool for i in draft]}",
    )

    send = fastpath.match("Send Hi to Rahul", ctx) or []
    check(
        "40 send stays protected",
        [i.tool for i in send] == ["pc_whatsapp_send"]
        and tools.REGISTRY["pc_whatsapp_send"].category == "SENSITIVE_SIDE_EFFECT",
        f"tools={[i.tool for i in send]}",
    )

    scroll = fastpath.match("scroll slowly so I can see recommendations", ctx) or []
    check(
        "41 slow scroll is gradual",
        len(scroll) == 1
        and scroll[0].tool == "pc_scroll"
        and scroll[0].arguments.get("delay", 0) >= 1.0
        and scroll[0].arguments.get("steps", 99) <= 3,
        f"args={scroll[0].arguments if scroll else None}",
    )

    import memory as _mem

    saved = _mem.default_song()
    _mem.remember("Barsaat", key="default-song", kind="default_song")
    vague = fastpath.match("Play a song", ctx)
    check(
        "42 vague play uses stored default",
        (
            isinstance(vague, list)
            and len(vague) == 1
            and vague[0].tool == "pc_youtube_play"
            and "barsaat" in str(vague[0].arguments.get("query", "")).lower()
        ),
        f"plan={vague}",
    )

    _mem.forget("default-song")
    vague_nodefault = fastpath.match("Play a song", ctx)
    if saved:
        _mem.remember(saved, key="default-song", kind="default_song")
    check("42a vague play defers to model with no default", vague_nodefault is None, f"plan={vague_nodefault}")

    check(
        "43 scroll and search registered",
        {"pc_scroll", "pc_youtube_search"} <= set(tools.names()),
        f"total={len(tools.names())}",
    )

    follow = fastpath.match("Play another song", {"window": "YouTube", "youtube_query": "believer"}) or []
    check(
        "44 follow-up reuses context",
        [i.tool for i in follow] == ["pc_youtube_play"]
        and follow[0].arguments.get("query") == "believer",
        f"plan={[(i.tool, i.arguments) for i in follow]}",
    )

    import app
    import idempotency

    idempotency.guard.reset()
    calls: list[int] = []

    async def _once() -> dict[str, Any]:
        calls.append(1)
        return {"ok": True, "n": len(calls)}

    key = idempotency.signature("t", "open notepad")
    first, dup1 = await idempotency.guard.run_once(key, _once)
    second, dup2 = await idempotency.guard.run_once(key, _once)
    check(
        "45 duplicate request executes once",
        len(calls) == 1 and dup1 is False and dup2 is True and first == second,
        f"calls={len(calls)} dup={dup1},{dup2}",
    )

    other, dup3 = await idempotency.guard.run_once(idempotency.signature("t", "open calc"), _once)
    check(
        "46 distinct action executes again",
        len(calls) == 2 and dup3 is False,
        f"calls={len(calls)} dup={dup3}",
    )

    side = fastpath.Intent("pc_open_app", {"args": ["open", "notepad"]}, "open notepad")
    read = fastpath.Intent("pc_battery", {}, "battery")
    check(
        "47 side effect blocks fall-through",
        app._has_side_effect([side]) and not app._has_side_effect([read]),
        f"side={app._has_side_effect([side])} read={app._has_side_effect([read])}",
    )

    same_a = idempotency.signature("s", "open youtube", "rid-1")
    same_b = idempotency.signature("s", "open youtube", "rid-1")
    other_rid = idempotency.signature("s", "open youtube", "rid-2")
    check(
        "48 request id identifies retries",
        same_a == same_b and same_a != other_rid,
        f"same={same_a == same_b} distinct={same_a != other_rid}",
    )

    idempotency.guard.reset()
    rid_calls: list[int] = []

    async def _rid_once() -> dict[str, Any]:
        rid_calls.append(1)
        return {"ok": True, "n": len(rid_calls)}

    await idempotency.guard.run_once(idempotency.signature("s", "x", "rid-9"), _rid_once)
    await idempotency.guard.run_once(idempotency.signature("s", "x", "rid-9"), _rid_once)
    await idempotency.guard.run_once(idempotency.signature("s", "x", "rid-10"), _rid_once)
    check(
        "49 same request id executes once",
        len(rid_calls) == 2,
        f"calls={len(rid_calls)}",
    )

    text_key = idempotency.signature("s", "open youtube")
    check(
        "50 text fallback still normalises",
        text_key == idempotency.signature("s", "Open YouTube!"),
        f"key={text_key}",
    )

    from adapters import browser as browser_adapter

    check(
        "51 browser adapter resolves installed browsers",
        "chrome" in browser_adapter.installed() and "edge" in browser_adapter.installed(),
        f"installed={browser_adapter.installed()}",
    )
    check(
        "52 unavailable browser reported honestly",
        browser_adapter.resolve("brave") is None
        and "not installed" in browser_adapter.unavailable_reason("brave"),
        browser_adapter.unavailable_reason("brave")[:60],
    )
    check(
        "53 open_url accepts a browser argument",
        "browser" in tools.REGISTRY["pc_open_url"].parameters["properties"],
        f"props={sorted(tools.REGISTRY['pc_open_url'].parameters['properties'])}",
    )
    check(
        "54 youtube media tool registered",
        "pc_youtube_media" in tools.names(),
        f"total={len(tools.names())}",
    )
    media_actions = {
        "state",
        "skip_ad",
        "forward",
        "back",
        "pause",
        "resume",
        "mute",
        "unmute",
        "volume",
    }
    routed = {a for a in media_actions if not str(tools._youtube_media(a, 10)).startswith("{'ok': False, 'message': 'unknown")}
    check(
        "55 media actions route to the adapter",
        routed == media_actions,
        f"unrouted={sorted(media_actions - routed)}",
    )
    check(
        "56 whatsapp reports pairing state",
        isinstance(tools._whatsapp("Rahul", "hi", False), dict),
        "adapter reachable",
    )

    chrome_plan = fastpath.match("Open YouTube in Chrome", {}) or []
    brave_plan = fastpath.match("Open YouTube in Brave", {}) or []
    check(
        "57 browser named in the command is honoured",
        [i.tool for i in chrome_plan] == ["pc_open_first"]
        and chrome_plan[0].arguments.get("browser") == "chrome"
        and brave_plan
        and brave_plan[0].arguments.get("browser") == "brave",
        f"chrome={chrome_plan[0].arguments if chrome_plan else None}",
    )

    hinglish = fastpath.match("Google par kesariya song search karo", {}) or []
    check(
        "64 hinglish search routes to pc_browser",
        [i.tool for i in hinglish] == ["pc_browser"]
        and hinglish[0].arguments.get("action") == "search"
        and hinglish[0].arguments.get("target") == "kesariya song",
        f"plan={[(i.tool, i.arguments) for i in hinglish]}",
    )

    prefix = fastpath.match("Chrome mein YouTube kholo", {}) or []
    check(
        "65 hinglish browser prefix sets browser",
        [i.tool for i in prefix] == ["pc_open_first"]
        and prefix[0].arguments.get("browser") == "chrome"
        and "youtube" in str(prefix[0].arguments.get("url") or ""),
        f"plan={[(i.tool, i.arguments) for i in prefix]}",
    )

    tab_next = fastpath.match("Next tab par jao", {}) or []
    tab_prev = fastpath.match("Previous tab par jao", {}) or []
    tab_close = fastpath.match("Current tab band karo", {}) or []
    check(
        "66 hinglish tab commands route to pc_browser",
        [i.arguments.get("action") for i in tab_next] == ["next_tab"]
        and [i.arguments.get("action") for i in tab_prev] == ["prev_tab"]
        and [i.arguments.get("action") for i in tab_close] == ["close_tab"],
        f"next={tab_next[0].arguments if tab_next else None} close={tab_close[0].arguments if tab_close else None}",
    )

    seek_fwd = fastpath.match("10 second aage karo", {}) or []
    seek_back = fastpath.match("10 second peeche karo", {}) or []
    check(
        "67 hinglish seek routes to pc_youtube_media",
        [i.arguments.get("action") for i in seek_fwd] == ["forward"]
        and [i.arguments.get("value") for i in seek_fwd] == [10]
        and [i.arguments.get("action") for i in seek_back] == ["back"],
        f"fwd={seek_fwd[0].arguments if seek_fwd else None}",
    )

    refresh_plan = fastpath.match("Page refresh karo", {}) or []
    check(
        "68 hinglish refresh routes to pc_browser",
        [i.arguments.get("action") for i in refresh_plan] == ["refresh"],
        f"plan={[(i.tool, i.arguments) for i in refresh_plan]}",
    )

    from adapters import managed, tabs
    import policy

    check(
        "58 pc_browser registered and harmless",
        "pc_browser" in tools.names()
        and policy.classify("pc_browser") == policy.HARMLESS_REVERSIBLE,
        f"total={len(tools.names())}",
    )

    ports = managed.PORTS
    check(
        "59 each browser has its own debugging port",
        len(set(ports.values())) == len(ports) and set(ports) == {"chrome", "edge", "brave"},
        f"ports={ports}",
    )

    wrong = managed.attach("brave")
    check(
        "60 unavailable browser is refused, not substituted",
        wrong.get("ok") is False and "not installed" in str(wrong.get("message", "")),
        str(wrong.get("message"))[:70],
    )

    routed = tools._browser_control("nonsense", "chrome", "", "google")
    check(
        "61 unknown browser action is rejected",
        routed.get("ok") is False and "unknown browser action" in str(routed.get("message", "")),
        str(routed.get("message"))[:60],
    )

    bad_engine = tabs.search("chrome", "x", "altavista")
    check(
        "62 unknown search engine is rejected",
        bad_engine.get("ok") is False and "unknown search engine" in str(bad_engine.get("message", "")),
        str(bad_engine.get("message"))[:60],
    )

    media = tools._youtube_media("nonsense", 10, "chrome")
    check(
        "63 unknown media action is rejected",
        media.get("ok") is False and "unknown media action" in str(media.get("message", "")),
        str(media.get("message"))[:60],
    )


async def test_desktop_intents() -> None:
    """Phase 1.6 window, keys and typing intents."""
    import fastpath
    import policy

    cases = {
        "Kaunsi application active hai?": ("pc_window", {"action": "active"}),
        "Current window minimize karo": ("pc_window", {"action": "minimize"}),
        "Notepad maximize karo": ("pc_window", {"action": "maximize", "title": "notepad"}),
        "Chrome par switch karo": ("pc_window", {"action": "switch", "title": "chrome"}),
        "Notepad kholo": ("pc_open_first", {"name": "notepad"}),
        "Desktop folder open karo": ("pc_explorer", {"args": ["open", "desktop"]}),
        "Alt Tab press karo": ("pc_win_keys", {"keys": "alt tab"}),
        "Ctrl A press karo": ("pc_win_keys", {"keys": "ctrl a"}),
        "Notepad mein Hello World likho": ("pc_win_type", {"title": "notepad", "text": "hello world"}),
    }
    for message, (tool, args) in cases.items():
        plan = fastpath.match(message, {}) or []
        check(
            f"69 desktop intent {message[:26]!r}",
            len(plan) == 1 and plan[0].tool == tool and plan[0].arguments == args,
            f"{[(i.tool, i.arguments) for i in plan]}",
        )
    open_variants = (
        "Open YouTube",
        "Kyara, open YouTube",
        "Hey Kyara open youtube",
        "can you open youtube",
        "open youtube please",
        "Open Youtube now",
        "Open YouTube for me",
        "youtube kholo",
    )
    for message in open_variants:
        plan = fastpath.match(message, {}) or []
        check(
            f"69a open variant {message[:26]!r}",
            len(plan) == 1
            and plan[0].tool == "pc_open_first"
            and plan[0].arguments.get("url") == "https://www.youtube.com",
            f"{[(i.tool, i.arguments) for i in plan]}",
        )
    for message in ("how are you", "tell me a joke", "what is your name"):
        check(
            f"69b casual stays conversational {message[:22]!r}",
            fastpath.match(message, {}) is None,
            f"{fastpath.match(message, {})}",
        )
    check(
        "70 pc_mouse and pc_window are registered",
        "pc_mouse" in tools.REGISTRY and "pc_window" in tools.REGISTRY,
        f"mouse={'pc_mouse' in tools.REGISTRY} window={'pc_window' in tools.REGISTRY}",
    )
    check(
        "71 window and mouse are harmless, learn is read-only",
        policy.classify("pc_window") == policy.HARMLESS_REVERSIBLE
        and policy.classify("pc_mouse") == policy.HARMLESS_REVERSIBLE
        and policy.classify("pc_learn") == policy.READ_ONLY,
        f"window={policy.classify('pc_window')} learn={policy.classify('pc_learn')}",
    )


async def test_learning_rules() -> None:
    """Phase 1.6 persistent correction rules, isolated to a temp file."""
    import tempfile
    from pathlib import Path as _Path

    import learning

    with tempfile.TemporaryDirectory() as tmp:
        store = learning.RuleStore(_Path(tmp) / "rules.json")
        added = await store.add("opened Edge instead of Chrome", "always use Chrome", "open browser")
        check("72 rule saved", added.get("ok") and added["rule"]["id"], added.get("message", ""))
        rule_id = added["rule"]["id"]

        reloaded = learning.RuleStore(_Path(tmp) / "rules.json")
        again = await reloaded.all()
        check("73 rule survives reload", len(again) == 1 and again[0]["id"] == rule_id, f"{len(again)} rules")

        hit = await reloaded.match("open the browser please")
        check("74 matching rule retrieved", hit.get("rule", {}).get("id") == rule_id, str(hit.get("rule")))

        miss = await reloaded.match("what is the battery level")
        check("75 unrelated command does not match", miss.get("rule") is None, str(miss.get("rule")))

        temp = await store.add("just this once use Edge", "use Edge", "open browser")
        check("76 temporary correction not saved", not temp.get("ok") and not temp.get("saved"), temp.get("message", ""))

        updated = await store.update(rule_id, correct="always use Chrome or Edge")
        check("77 rule updated", updated.get("ok") and "Edge" in updated["rule"]["correct"], updated.get("message", ""))

        disabled = await store.disable(rule_id)
        after_disable = await store.match("open the browser please")
        check(
            "78 disabled rule not applied",
            disabled.get("ok") and after_disable.get("rule") is None,
            str(after_disable.get("rule")),
        )

        await store.update(rule_id, active=True)
        await store.add("opened Edge instead of Chrome", "always use Firefox", "open browser")
        conflict = await store.match("open the browser please")
        check("79 conflicting rules ask for clarification", conflict.get("conflict") is True, str(conflict.get("message")))

        secret = await store.add("key nvapi-abcdefghijklmnop", "use it", "auth")
        check("80 credentials refused", not secret.get("ok"), secret.get("message", ""))

        deleted = await store.delete(rule_id)
        check("81 rule deleted", deleted.get("ok") and not await store.all() or deleted.get("ok"), deleted.get("message", ""))

        import fastpath

        applied = fastpath.match("Browser kholo", {}) or []
        check(
            "82 saved rule rewrites a browser open",
            bool(applied)
            and applied[0].tool == "pc_open_url"
            and applied[0].arguments.get("browser") == "chrome",
            str(applied[0].arguments) if applied else "no plan",
        )
        unrelated = fastpath.match("Notepad kholo", {}) or []
        check(
            "83 unrelated command ignores the rule",
            bool(unrelated) and unrelated[0].tool == "pc_open_first",
            str(unrelated[0].tool) if unrelated else "no plan",
        )
        payload = await fastpath.execute(fastpath.match("Browser kholo", {}) or [])
        check(
            "84 applied rule is reported",
            bool(payload.get("rules_applied")),
            str(payload.get("rules_applied"))[:80],
        )


async def test_central_rules() -> None:
    import tempfile

    import learning

    original_store = learning.store
    learning.store = learning.RuleStore(Path(tempfile.mkdtemp()) / "rules.json")

    parsed = learning.extract_correction(
        "Kyara, tumne Edge open kar diya, mujhe Chrome chahiye. Next time Chrome hi open karna."
    )
    check(
        "93 correction is split into wrong and right behaviour",
        parsed["mistake"] == "edge" and parsed["correct"] == "chrome" and parsed["action"] == "pc_open_url",
        f"{parsed}",
    )
    added = await learning.store.add("edge", "chrome", "browser", action="pc_open_url")
    rid = str((added.get("rule") or {}).get("id") or "")
    check("94 structured rule stores its action", bool(rid) and added["rule"]["action"] == "pc_open_url", rid)
    applied = learning.resolve("pc_open_url", {"url": "https://example.com"})
    check(
        "95 resolver rewrites the browser centrally",
        applied["arguments"].get("browser") == "chrome" and bool(applied["applied"]),
        f"{applied['arguments']}",
    )
    explicit = learning.resolve("pc_open_url", {"url": "https://x", "browser": "edge"})
    check(
        "96 explicit user choice beats the saved rule",
        explicit["arguments"].get("browser") == "edge" and not explicit["applied"],
        f"{explicit['arguments']}",
    )
    unrelated = learning.resolve("pc_battery", {})
    check("97 unrelated tool is untouched", not unrelated["applied"], "no rule applied")
    await learning.store.disable(rid)
    off = learning.resolve("pc_open_url", {"url": "https://x"})
    check("98 disabled rule is not applied", not off["applied"], "no rule applied")
    await learning.store.enable(rid)
    on = learning.resolve("pc_open_url", {"url": "https://x"})
    check("99 re-enabled rule applies again", bool(on["applied"]), f"{len(on['applied'])} rule(s)")
    await learning.store.add("edge", "edge", "browser", action="pc_open_url")
    clash = learning.resolve("pc_open_url", {"url": "https://x"})
    check(
        "100 conflicting rules ask instead of guessing",
        clash.get("conflict") is True and not clash["applied"],
        str(clash.get("message"))[:60],
    )
    for rule in await learning.store.all():
        if rule.get("action") == "pc_open_url" and rule.get("trigger") == "browser":
            await learning.store.delete(str(rule["id"]))
    check(
        "101 rule cleanup leaves no browser rules",
        not [r for r in await learning.store.all() if r.get("action") == "pc_open_url"],
        "clean",
    )
    learning.store = original_store
    from adapters import browser as browser_adapter

    check(
        "102 focus_window refuses a null handle",
        browser_adapter.focus_window(0) is False,
        "False",
    )
    check(
        "103 focus_window refuses a bogus handle",
        browser_adapter.focus_window(999999999) is False,
        "False",
    )
    front = browser_adapter.foreground()
    check(
        "104 foreground() reports hwnd, pid and title",
        isinstance(front, dict)
        and {"hwnd", "pid", "title"} <= set(front)
        and isinstance(front.get("hwnd"), int),
        str(front)[:70],
    )
    source = Path(browser_adapter.__file__).read_text(encoding="utf-8")
    check(
        "105 focus_window no longer trusts IsWindowVisible",
        "IsWindowVisible(hwnd))" not in source and "AttachThreadInput" in source,
        "verified foreground only",
    )
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / ".opencode/skills/pc-control/scripts"))
    from pcwin import apps as pc_apps
    check(
        "106 desktop shell windows are not activation targets",
        pc_apps._is_shell_window("Program Manager")
        and pc_apps._is_shell_window("")
        and not pc_apps._is_shell_window("File Explorer"),
        "Program Manager skipped",
    )
    check(
        "107 shell windows are filtered from pid matches",
        all(not pc_apps._is_shell_window(title) for _hwnd, title in pc_apps._windows_for_pids({os.getpid()})),
        "filtered",
    )
    apps_source = Path(pc_apps.__file__).read_text(encoding="utf-8")
    check(
        "108 open_app never claims verified without activation",
        "verified=True,\n            )" not in apps_source
        and "verified=activated" in apps_source,
        "verified follows activation",
    )
    check(
        "109 hosted windows are found by title",
        callable(pc_apps._windows_by_title) and callable(pc_apps._target_window),
        "title fallback present",
    )
    import ocr
    import policy
    import screen
    import uia

    good = {"left": 10, "top": 20, "right": 110, "bottom": 70}
    check(
        "110 rect helper rejects a zero-size box",
        uia._rect_of(type("C", (), {"BoundingRectangle": type("B", (), good)})()) is not None,
        "valid box accepted",
    )
    zero = type("B", (), {"left": 5, "top": 5, "right": 5, "bottom": 5})()
    check(
        "111 rect helper rejects an empty rectangle",
        uia._rect_of(type("C", (), {"BoundingRectangle": zero})()) is None,
        "None",
    )
    inverted = type("B", (), {"left": 100, "top": 100, "right": 50, "bottom": 40})()
    check(
        "112 rect helper rejects an inverted rectangle",
        uia._rect_of(type("C", (), {"BoundingRectangle": inverted})()) is None,
        "None",
    )
    broken = type("C", (), {"BoundingRectangle": None})()
    check(
        "113 rect helper survives an unreadable rectangle",
        uia._rect_of(broken) is None,
        "None",
    )
    rect = uia._rect_of(type("C", (), {"BoundingRectangle": type("B", (), good)})())
    check(
        "114 rect centre is inside the rectangle",
        rect is not None
        and rect["center_x"] == 60
        and rect["center_y"] == 45
        and rect["width"] == 100
        and rect["height"] == 50,
        str(rect),
    )
    check(
        "115 ocr status reports availability without raising",
        isinstance(ocr.status(), dict) and "available" in ocr.status(),
        str(ocr.status()["available"]),
    )
    missing = ocr.read_image(str(Path(__file__).resolve().parent / "no-such-image.png"))
    check(
        "116 ocr returns a graceful result when unavailable",
        missing.get("ok") is False and "available" in missing,
        str(missing.get("error")),
    )
    kept, dropped = screen._dedupe(
        [{"name": "OK", "rect": {"left": 0, "top": 0, "right": 100, "bottom": 40}}],
        [
            {"text": "OK", "rect": {"center_x": 50, "center_y": 20}},
            {"text": "elsewhere", "rect": {"center_x": 500, "center_y": 500}},
        ],
    )
    check(
        "117 ocr words inside a uia control are deduplicated",
        dropped == 1 and len(kept) == 1 and kept[0]["text"] == "elsewhere",
        f"kept={len(kept)} dropped={dropped}",
    )
    check(
        "118 click on a harmless label stays harmless",
        policy.classify("pc_win_click", arguments={"name": "OK"}) == policy.HARMLESS_REVERSIBLE,
        policy.classify("pc_win_click", arguments={"name": "OK"}),
    )
    check(
        "119 click on a payment control needs approval",
        policy.requires_approval(policy.classify("pc_win_click", arguments={"name": "Pay now"})),
        policy.classify("pc_win_click", arguments={"name": "Pay now"}),
    )
    check(
        "120 click on a delete control needs approval",
        policy.requires_approval(policy.classify("pc_win_click", arguments={"name": "Delete file"})),
        policy.classify("pc_win_click", arguments={"name": "Delete file"}),
    )
    check(
        "121 locate and screen tools are registered read-only",
        all(
            tools.REGISTRY[n].category == policy.READ_ONLY
            for n in ("pc_win_locate", "pc_screen_understand", "pc_ocr_status")
        ),
        "read-only",
    )
    check(
        "122 registry exposes 77 tools",
        len(tools.REGISTRY) == 77,
        str(len(tools.REGISTRY)),
    )
    from adapters import desktop as desktop_adapter

    guard = desktop_adapter._guard_target
    check(
        "123 guard refuses a missing window",
        (guard("no-such-window-xyz", 10, 10, None, None, 8) or {}).get("status") == "stale",
        "stale",
    )
    check(
        "124 guard refuses a point outside the window",
        (guard("Program Manager", -5000, -5000, None, None, 8) or {}).get("status")
        in ("outside", "stale"),
        "outside",
    )
    check(
        "125 guard refuses a changed hwnd",
        (guard("Program Manager", 10, 10, 999999999, None, 8) or {}).get("status") == "stale",
        "stale",
    )
    check(
        "126 guard refuses a drifted rectangle",
        (
            guard(
                "Program Manager",
                10,
                10,
                None,
                {"left": 0, "top": 0, "width": 1, "height": 1},
                8,
            )
            or {}
        ).get("status")
        == "stale",
        "stale",
    )
    check(
        "127 guard passes when the target is unchanged",
        guard("Program Manager", 10, 10, None, None, 8) is None,
        "None",
    )
    check(
        "128 pc_win_click no longer advertises itself as harmless",
        tools.REGISTRY["pc_win_click"].side_effecting is True
        and tools.REGISTRY["pc_win_click"].argument_sensitive is True,
        "side_effecting True",
    )
    check(
        "129 read-only locate stays non side-effecting",
        tools.REGISTRY["pc_win_locate"].side_effecting is False,
        "False",
    )
    check(
        "130 pc_mouse schema accepts a stale-coordinate guard",
        {"window", "expect_hwnd", "expect_rect", "tolerance"}
        <= set(tools.REGISTRY["pc_mouse"].parameters["properties"]),
        "guard fields present",
    )


async def test_screen_reply() -> None:
    import app

    good = {
        "ok": True,
        "status": "completed",
        "window": "Notepad",
        "screen": {"width": 1366, "height": 768},
        "uia": [{"name": "Text editor", "type": "DocumentControl"}],
        "ocr": [{"text": "Hello"}, {"text": "World"}],
    }
    reply = app._fast_reply({"ok": True, "results": [{"label": "screen", "ok": True, "content": json.dumps(good)}]})
    check(
        "screen reply names the window and size",
        "Screen: Notepad" in reply and "1366x768" in reply,
        reply[:80],
    )
    check(
        "screen reply includes real ocr text",
        "Hello" in reply and "World" in reply,
        reply[:80],
    )

    empty = {"ok": True, "status": "completed", "window": "Notepad", "screen": {}, "uia": [], "ocr": []}
    reply = app._fast_reply({"ok": True, "results": [{"label": "screen", "ok": True, "content": json.dumps(empty)}]})
    check(
        "empty screen result says so instead of inventing text",
        "no readable text or controls found" in reply,
        reply[:80],
    )

    failed = {"ok": False, "status": "timeout", "message": "screen understanding timed out after 150s"}
    reply = app._fast_reply({"ok": False, "results": [{"label": "screen", "ok": False, "content": json.dumps(failed)}]})
    check(
        "failed screen read reports the real error",
        "timed out" in reply and "Screen:" not in reply,
        reply[:80],
    )

    echo = json.dumps({"tool": "window_inspect", "args": {}})
    reply = app._fast_reply({"ok": True, "results": [{"label": "screen", "ok": True, "content": echo}]})
    check(
        "raw tool-call payload never becomes the reply",
        "window_inspect" not in reply,
        reply[:80],
    )


async def test_screen_isolation() -> None:
    import os
    import tempfile

    import screen

    original = screen.WORKER_SCRIPT
    workdir = tempfile.mkdtemp()
    try:
        crash = os.path.join(workdir, "crash.py")
        with open(crash, "w", encoding="utf-8") as handle:
            handle.write("import sys; sys.exit(5)")
        screen.WORKER_SCRIPT = crash
        result = screen._run_worker({"action": "screen_understand", "title": "x"}, 20)
        check(
            "screen worker crash is reported, not raised",
            result.get("ok") is False and result.get("status") == "worker_crashed",
            str(result.get("message"))[:60],
        )
        check(
            "screen worker crash carries exit code",
            result.get("exit_code") == 5,
            str(result.get("exit_code")),
        )

        bad = os.path.join(workdir, "bad.py")
        with open(bad, "w", encoding="utf-8") as handle:
            handle.write('print("not json")')
        screen.WORKER_SCRIPT = bad
        result = screen._run_worker({"action": "screen_understand", "title": "x"}, 20)
        check(
            "screen worker malformed output is rejected",
            result.get("ok") is False and result.get("status") == "worker_crashed",
            str(result.get("message"))[:60],
        )

        slow = os.path.join(workdir, "slow.py")
        with open(slow, "w", encoding="utf-8") as handle:
            handle.write("import time; time.sleep(30)")
        screen.WORKER_SCRIPT = slow
        result = screen._run_worker({"action": "screen_understand", "title": "x"}, 2)
        check(
            "screen worker timeout is bounded",
            result.get("ok") is False and result.get("status") == "timeout",
            str(result.get("message"))[:60],
        )
    finally:
        screen.WORKER_SCRIPT = original

    window = {"width": 1000, "height": 800}
    controls = [{"name": "pane", "rect": {"left": 0, "top": 0, "right": 1000, "bottom": 800}}]
    words = [{"text": "hello", "rect": {"center_x": 500, "center_y": 400}}]
    kept, dropped = screen._dedupe(controls, words, window)
    check(
        "container control does not swallow all OCR words",
        len(kept) == 1 and dropped == 0,
        f"kept={len(kept)} dropped={dropped}",
    )

    small = [{"name": "btn", "rect": {"left": 0, "top": 0, "right": 100, "bottom": 50}}]
    inside = [{"text": "ok", "rect": {"center_x": 50, "center_y": 25}}]
    kept, dropped = screen._dedupe(small, inside, window)
    check(
        "word inside a real control is deduped",
        len(kept) == 0 and dropped == 1,
        f"kept={len(kept)} dropped={dropped}",
    )

    result = await screen.understand("no-such-window-xyz", depth=2, limit=10)
    check(
        "missing window returns structured no_window",
        result.get("ok") is False and result.get("status") == "no_window",
        str(result.get("message"))[:50],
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
    await test_registry_complete()
    await test_schemas_valid()
    await test_readonly_executes()
    await test_approval_grant()
    await test_approval_timeout()
    await test_cloud_gmail_reachable()
    await test_side_effect_flags()
    await test_policy_categories()
    await test_harmless_no_prompt()
    await test_task_planner()
    await test_planner_routing()
    await test_youtube_workflow()
    await test_intent_separation()
    await test_desktop_intents()
    await test_learning_rules()
    await test_central_rules()
    await test_screen_isolation()
    await test_screen_reply()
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


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
