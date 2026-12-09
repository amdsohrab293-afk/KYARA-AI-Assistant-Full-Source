from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

import nvidia_router as nr
from config import settings

RESULTS: list[tuple[str, bool, str]] = []
_real_post = httpx.AsyncClient.post
_real_stream = httpx.AsyncClient.stream


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}{(' - ' + detail) if detail else ''}")


def fresh() -> nr.NvidiaRouter:
    return nr.NvidiaRouter()


def response(status: int, body: dict | None = None, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(
        status,
        headers=headers or {},
        json=body if body is not None else {"error": {"message": f"status {status}"}},
        request=httpx.Request("POST", "https://integrate.api.nvidia.com/v1/chat/completions"),
    )


def ok_body(text: str, tool_calls: list | None = None) -> dict:
    message: dict = {"role": "assistant", "content": text}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {"choices": [{"message": message}]}


def make_post(plan: dict[str, object], seen: list[str]):
    async def patched(self, url, *args, **kwargs):
        model = (kwargs.get("json") or {}).get("model")
        seen.append(model)
        action = plan.get(model)
        if action is None:
            return response(200, ok_body("unexpected"))
        if isinstance(action, Exception):
            raise action
        if isinstance(action, tuple):
            status, headers = action
            return response(status, headers=headers)
        if isinstance(action, dict):
            return response(200, action)
        return response(200, ok_body(str(action)))

    return patched


async def run_complete(plan: dict[str, object]) -> tuple[dict, list[str]]:
    seen: list[str] = []
    httpx.AsyncClient.post = make_post(plan, seen)
    try:
        result = await fresh().complete([{"role": "user", "content": "hi"}])
    finally:
        httpx.AsyncClient.post = _real_post
    return result, seen


async def test_status_failovers() -> None:
    m1, m2 = settings.nvidia_model_1, settings.nvidia_model_2
    for status in (429, 502, 503, 504, 408, 500):
        result, seen = await run_complete({m1: (status, {}), m2: "SECOND OK"})
        check(
            f"A-D {status} -> secondary",
            seen[:2] == [m1, m2] and result["reply"] == "SECOND OK" and result["error"] is None,
            f"seq={seen}",
        )


async def test_timeout_failover() -> None:
    m1, m2 = settings.nvidia_model_1, settings.nvidia_model_2
    result, seen = await run_complete({m1: httpx.ReadTimeout("boom"), m2: "SECOND OK"})
    check("E read timeout -> secondary", seen[:2] == [m1, m2] and result["reply"] == "SECOND OK", f"seq={seen}")
    result, seen = await run_complete({m1: httpx.ConnectError("boom"), m2: "SECOND OK"})
    check("E connect error -> secondary", seen[:2] == [m1, m2] and result["reply"] == "SECOND OK", f"seq={seen}")


async def test_third_fallback() -> None:
    m1, m2, m3 = settings.nvidia_model_1, settings.nvidia_model_2, settings.nvidia_model_3
    result, seen = await run_complete({m1: (429, {}), m2: (503, {}), m3: "THIRD OK"})
    check("F primary+secondary fail -> third", seen[:3] == [m1, m2, m3] and result["reply"] == "THIRD OK", f"seq={seen}")


async def test_all_unavailable() -> None:
    plan = {getattr(settings, f"nvidia_model_{i}"): (429, {}) for i in (1, 2, 3, 4)}
    result, seen = await run_complete(plan)
    bounded = len(seen) <= settings.nvidia_max_attempts
    check(
        "G all four unavailable -> graceful",
        result["reply"] is None and result["error"] == "all models unavailable" and bounded,
        f"attempts={len(seen)} max={settings.nvidia_max_attempts}",
    )


async def test_retry_after() -> None:
    router = fresh()
    slot = router.slots()[0]
    now = 1000.0
    until = router._cooldown_from_headers(httpx.Headers({"retry-after": "7"}), now, slot)
    check("H retry-after seconds", abs(until - 1007.0) < 0.01, f"until={until}")
    until = router._cooldown_from_headers(
        httpx.Headers({"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}), now, slot
    )
    check("H retry-after http-date", until > now, f"until={until}")
    until = router._cooldown_from_headers(httpx.Headers({"x-ratelimit-reset-requests": "250ms"}), now, slot)
    check("H reset header ms", abs(until - 1000.25) < 0.01, f"until={until}")


async def test_recovery() -> None:
    m1, m2 = settings.nvidia_model_1, settings.nvidia_model_2
    router = fresh()
    seen: list[str] = []
    httpx.AsyncClient.post = make_post({m1: (429, {"retry-after": "1"}), m2: "SECOND OK"}, seen)
    try:
        first = await router.complete([{"role": "user", "content": "hi"}])
        state_open = router.status()[0]["state"]
        await asyncio.sleep(1.5)
        httpx.AsyncClient.post = make_post({m1: "PRIMARY OK", m2: "SECOND OK"}, seen)
        second = await router.complete([{"role": "user", "content": "hi"}])
    finally:
        httpx.AsyncClient.post = _real_post
    check(
        "I cooldown opens circuit",
        first["reply"] == "SECOND OK" and state_open in {"OPEN", "HALF_OPEN"},
        f"state={state_open}",
    )
    # Equal-priority rotation: the serving model keeps serving (no unnecessary
    # switching); the recovered primary becomes eligible, not immediately re-promoted.
    check(
        "I sticky continues after recovery",
        second["reply"] == "SECOND OK" and seen[-1] == m2,
        f"last={seen[-1]}",
    )
    primary_state = router.status()[0]
    check(
        "I recovered model eligible again",
        primary_state["available"] and primary_state["state"] in {"HEALTHY", "RECOVERED", "HALF_OPEN"},
        f"state={primary_state['state']} available={primary_state['available']}",
    )
    httpx.AsyncClient.post = make_post({m1: "PRIMARY OK", m2: "SECOND OK"}, seen)
    try:
        third = await router.complete([{"role": "user", "content": "hi"}])
    finally:
        httpx.AsyncClient.post = _real_post
    await router._penalise(router.slots()[1], 60.0, "429")
    await router._penalise(router.slots()[2], 60.0, "429")
    await router._penalise(router.slots()[3], 60.0, "429")
    httpx.AsyncClient.post = make_post({m1: "PRIMARY OK"}, seen)
    try:
        fourth = await router.complete([{"role": "user", "content": "hi"}])
    finally:
        httpx.AsyncClient.post = _real_post
    check(
        "I recovered model chosen when sticky limited",
        fourth["reply"] == "PRIMARY OK" and seen[-1] == m1,
        f"last={seen[-1]} third={third['reply']}",
    )


async def test_timeouts_config() -> None:
    router = fresh()
    values = [router._timeout(s) for s in router.slots()]
    check("J per-model timeouts", values == list(settings.nvidia_timeouts), f"{values}")


async def test_concurrency() -> None:
    m1, m2 = settings.nvidia_model_1, settings.nvidia_model_2
    router = fresh()
    seen: list[str] = []
    httpx.AsyncClient.post = make_post({m1: "OK", m2: "OK"}, seen)
    try:
        results = await asyncio.gather(*[router.complete([{"role": "user", "content": f"q{i}"}]) for i in range(6)])
    finally:
        httpx.AsyncClient.post = _real_post
    ok = sum(1 for r in results if r["reply"] == "OK" and r["error"] is None)
    check("K concurrent requests", ok == 6, f"{ok}/6")


class FakeStream:
    def __init__(self, status: int, lines: list[str], headers: dict | None = None):
        self.status_code = status
        self._lines = lines
        self.headers = httpx.Headers(headers or {})

    async def aread(self):
        return b""

    async def aiter_lines(self):
        for line in self._lines:
            yield line

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


def make_stream(plan: dict[str, object], seen: list[str]):
    class Ctx:
        def __init__(self, inner):
            self.inner = inner

        async def __aenter__(self):
            return self.inner

        async def __aexit__(self, *args):
            return False

    def patched(self, method, url, *args, **kwargs):
        model = (kwargs.get("json") or {}).get("model")
        seen.append(model)
        action = plan.get(model)
        if isinstance(action, tuple):
            status, headers = action
            return Ctx(FakeStream(status, [], headers))
        lines = [f'data: {json.dumps({"choices": [{"delta": {"content": piece}}]})}' for piece in action]
        lines.append("data: [DONE]")
        return Ctx(FakeStream(200, lines))

    return patched


async def test_streaming() -> None:
    m1, m2 = settings.nvidia_model_1, settings.nvidia_model_2
    seen: list[str] = []
    httpx.AsyncClient.stream = make_stream({m1: (429, {}), m2: ["SEC", "OND"]}, seen)
    try:
        events = [e async for e in fresh().stream([{"role": "user", "content": "hi"}])]
    finally:
        httpx.AsyncClient.stream = _real_stream
    text = "".join(v for k, v in events if k == "delta")
    check("L stream failover before first token", text == "SECOND" and seen[:2] == [m1, m2], f"text={text!r}")

    seen2: list[str] = []

    class PartialStream(FakeStream):
        async def aiter_lines(self):
            yield f'data: {json.dumps({"choices": [{"delta": {"content": "PART"}}]})}'
            raise httpx.ReadTimeout("mid-stream")

    class Ctx:
        def __init__(self, inner):
            self.inner = inner

        async def __aenter__(self):
            return self.inner

        async def __aexit__(self, *args):
            return False

    def patched(self, method, url, *args, **kwargs):
        seen2.append((kwargs.get("json") or {}).get("model"))
        return Ctx(PartialStream(200, []))

    httpx.AsyncClient.stream = patched
    try:
        events = [e async for e in fresh().stream([{"role": "user", "content": "hi"}])]
    finally:
        httpx.AsyncClient.stream = _real_stream
    text = "".join(v for k, v in events if k == "delta")
    done = [v for k, v in events if k == "done"]
    check(
        "M stream failure after partial output",
        text == "PART" and len(seen2) == 1 and done and done[0].get("partial") is True,
        f"text={text!r} attempts={len(seen2)}",
    )


async def test_tool_dedupe() -> None:
    m1, m2 = settings.nvidia_model_1, settings.nvidia_model_2
    calls = [{"id": "call_1", "type": "function", "function": {"name": "open_app", "arguments": "{}"}}]
    executed: list[str] = []

    def execute(tool_calls):
        for call in tool_calls:
            if call["id"] not in executed:
                executed.append(call["id"])

    seen: list[str] = []
    httpx.AsyncClient.post = make_post({m1: (503, {}), m2: ok_body("", calls)}, seen)
    try:
        result = await fresh().complete([{"role": "user", "content": "open"}])
    finally:
        httpx.AsyncClient.post = _real_post
    execute(result["tool_calls"])
    execute(result["tool_calls"])
    check(
        "N tool call retry safety",
        len(result["tool_calls"]) == 1 and executed == ["call_1"],
        f"executed={executed}",
    )

    router = fresh()
    seen2: list[str] = []
    httpx.AsyncClient.post = make_post({m1: "ONCE", m2: "ONCE"}, seen2)
    try:
        a = await router.complete([{"role": "user", "content": "same"}], dedupe_key="conv:1")
        b = await router.complete([{"role": "user", "content": "same"}], dedupe_key="conv:1")
    finally:
        httpx.AsyncClient.post = _real_post
    check("O duplicate request protection", a["reply"] == b["reply"] == "ONCE" and len(seen2) == 1, f"calls={len(seen2)}")


async def test_half_open() -> None:
    m1, m2 = settings.nvidia_model_1, settings.nvidia_model_2

    router = fresh()
    slot = router.slots()[0]
    await router._penalise(slot, 0.05, "http 503")
    await asyncio.sleep(0.2)
    check("P half-open after cooldown", router.status()[0]["state"] == "HALF_OPEN", f"state={router.status()[0]['state']}")

    seen: list[str] = []

    async def slow_post(self, url, *args, **kwargs):
        model = (kwargs.get("json") or {}).get("model")
        seen.append(model)
        if model == m1:
            await asyncio.sleep(0.15)
            return response(200, ok_body("PROBE OK"))
        return response(200, ok_body("SECOND OK"))

    httpx.AsyncClient.post = slow_post
    try:
        await asyncio.gather(*[router.complete([{"role": "user", "content": f"q{i}"}]) for i in range(3)])
    finally:
        httpx.AsyncClient.post = _real_post
    probes = seen.count(m1)
    check("P single concurrent probe", probes == 1, f"probes={probes} seq={seen}")
    check(
        "Q probe success restores traffic",
        router.status()[0]["state"] in ("HEALTHY", "RECOVERED") and slot.consecutive_failures == 0,
        f"state={router.status()[0]['state']} failures={slot.consecutive_failures}",
    )

    router2 = fresh()
    slot2 = router2.slots()[0]
    await router2._penalise(slot2, 0.05, "http 503")
    await asyncio.sleep(0.2)
    seen2: list[str] = []
    httpx.AsyncClient.post = make_post({m1: (503, {}), m2: "SECOND OK"}, seen2)
    try:
        result = await router2.complete([{"role": "user", "content": "hi"}])
    finally:
        httpx.AsyncClient.post = _real_post
    state = router2.status()[0]
    check(
        "R probe failure reopens circuit",
        result["reply"] == "SECOND OK" and state["state"] == "OPEN" and state["cooldown_s"] > 0,
        f"state={state['state']} cooldown={state['cooldown_s']}",
    )


async def main() -> int:
    await test_status_failovers()
    await test_timeout_failover()
    await test_third_fallback()
    await test_all_unavailable()
    await test_retry_after()
    await test_recovery()
    await test_timeouts_config()
    await test_concurrency()
    await test_streaming()
    await test_tool_dedupe()
    await test_half_open()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n{passed}/{total} regression checks passed")
    Path(__file__).resolve().parent.joinpath("regression_result.json").write_text(
        json.dumps([{"name": n, "pass": ok, "detail": d} for n, ok, d in RESULTS], indent=2),
        encoding="utf-8",
    )
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
