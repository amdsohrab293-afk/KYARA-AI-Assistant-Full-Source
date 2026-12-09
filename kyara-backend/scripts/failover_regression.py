"""Failover + WhatsApp random-selection regression tests.

Covers the two upgrades:
  1. WhatsApp contact ambiguity: "anyone randomly send" resolves a pending
     contact question to exactly one listed candidate.
  2. LLM failover: malformed/empty output, timeouts, 429 and 500 are treated
     as failed attempts, the next model takes over, raw provider syntax never
     reaches the user, and retries after an uncertain send never duplicate.
"""
from __future__ import annotations

import asyncio
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

PASS = 0
FAIL = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"PASS {name} {detail}")
    else:
        FAIL += 1
        print(f"FAIL {name} {detail}")


class FakeResponse:
    def __init__(self, status_code: int, content: str = "", tool_calls=None) -> None:
        self.status_code = status_code
        self._content = content
        self._tool_calls = tool_calls or []
        self.headers = httpx.Headers({})
        self.text = ""

    def json(self):
        return {
            "choices": [
                {
                    "message": {"content": self._content, "tool_calls": self._tool_calls},
                    "finish_reason": "stop",
                }
            ]
        }

    async def aread(self):
        return b""

    async def aiter_lines(self):
        if self._content:
            yield "data: " + json.dumps(
                {"choices": [{"delta": {"content": self._content}}]}
            )
        yield "data: [DONE]"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeClient:
    """Stands in for httpx.AsyncClient; plays a scripted list of outcomes."""

    script: list = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, headers=None, json=None):
        outcome = FakeClient.script.pop(0) if FakeClient.script else None
        if outcome is None:
            return FakeResponse(500)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def stream(self, method, url, headers=None, json=None):
        outer = self

        class _Ctx:
            async def __aenter__(self):
                return await outer.post(url, headers=headers, json=json)

            async def __aexit__(self, *exc):
                return False

        return _Ctx()


async def test_failover():
    import nvidia_router as nr

    nr.httpx.AsyncClient = FakeClient
    router = nr.router
    if not router.enabled:
        print("SKIP failover tests: router disabled (no keys configured)")
        return

    def fresh_router():
        router._build()
        for slot in router.slots():
            slot.cooldown_until = 0.0
            slot.disabled = False
            slot.window.clear()
            slot.consecutive_failures = 0

    messages = [{"role": "user", "content": "hi"}]

    # F1 malformed first model -> failover -> clean reply
    fresh_router()
    FakeClient.script = [
        FakeResponse(200, content="]<]minimax[>[<tool_call>garbage"),
        FakeResponse(200, content="clean reply from the fallback model"),
    ]
    result = await router.complete(messages)
    check(
        "F1 malformed output fails over",
        result.get("error") is None
        and result.get("reply") == "clean reply from the fallback model"
        and not nr.reply_leak_category(result.get("reply") or ""),
        f"reply={str(result.get('reply'))[:60]!r} error={result.get('error')}",
    )

    # F2 timeout -> next model
    fresh_router()
    FakeClient.script = [
        httpx.TimeoutException("boom"),
        FakeResponse(200, content="answered after timeout"),
    ]
    result = await router.complete(messages)
    check(
        "F2 timeout fails over",
        result.get("error") is None and result.get("reply") == "answered after timeout",
        f"reply={str(result.get('reply'))[:60]!r} error={result.get('error')}",
    )

    # F3 429 -> 500 -> ok
    fresh_router()
    FakeClient.script = [
        FakeResponse(429),
        FakeResponse(500),
        FakeResponse(200, content="answered after rate limits"),
    ]
    result = await router.complete(messages)
    check(
        "F3 429/500 fail over",
        result.get("error") is None and result.get("reply") == "answered after rate limits",
        f"reply={str(result.get('reply'))[:60]!r} error={result.get('error')}",
    )

    # F4 tool call emitted as text is normalised into tool_calls
    fresh_router()
    tc_open, tc_close = "<tool_call>", "</" + "tool_call>"
    block = (
        tc_open
        + json.dumps({"tool": "pc_volume", "arguments": {"args": ["set", "45"]}})
        + tc_close
    )
    FakeClient.script = [FakeResponse(200, content=block)]
    result = await router.complete(messages)
    check(
        "F4 text tool call normalised",
        result.get("error") is None
        and len(result.get("tool_calls") or []) == 1
        and result["tool_calls"][0]["function"]["name"] == "pc_volume"
        and result.get("reply") == "",
        f"calls={result.get('tool_calls')} reply={str(result.get('reply'))[:60]!r}",
    )

    # F5 all models malformed/empty/unavailable -> clean error, nothing leaked
    fresh_router()
    from config import settings as cfg

    object.__setattr__(cfg, "nvidia_queue_timeout", 1)
    FakeClient.script = [
        FakeResponse(200, content="]<]minimax[>[<tool_call>x"),
        FakeResponse(200, content=""),
        FakeResponse(500),
        FakeResponse(429),
        httpx.TimeoutException("boom"),
        FakeResponse(500),
        FakeResponse(429),
        FakeResponse(200, content="]<]minimax[>[<tool_call>y"),
        FakeResponse(500),
        FakeResponse(500),
        FakeResponse(500),
        FakeResponse(500),
    ]
    result = await router.complete(messages)
    object.__setattr__(cfg, "nvidia_queue_timeout", 30)
    combined = f"{result.get('reply') or ''}{result.get('error') or ''}"
    check(
        "F5 all models fail -> clean error, nothing leaked",
        "<tool_call" not in combined
        and "minimax" not in combined.lower()
        and result.get("error"),
        f"error={result.get('error')!r}",
    )

    # F6 tool loop leak guard: leaky reply becomes a clean error
    fresh_router()
    import tool_loop

    original_complete = router.complete

    async def leaky_complete(messages, **kwargs):
        return {
            "reply": "]<]minimax[>[<tool_call>garbage",
            "model": "test",
            "error": None,
            "tool_calls": [],
            "finish_reason": "stop",
        }

    router.complete = leaky_complete
    try:
        outcome = await tool_loop.run([{"role": "user", "content": "hi"}])
    finally:
        router.complete = original_complete
    check(
        "F6 tool loop never returns leaked output",
        outcome.get("error")
        and "<tool_call" not in (outcome.get("reply") or "")
        and "minimax" not in (outcome.get("reply") or ""),
        f"reply={outcome.get('reply')!r} error={outcome.get('error')!r}",
    )

    # F7 streaming failover: leaked prefix never emitted
    fresh_router()
    FakeClient.script = [
        FakeResponse(200, content="]<]minimax[>[<tool_call>garbage"),
        FakeResponse(200, content="clean streamed reply"),
    ]
    deltas = []
    async for kind, payload in router.stream(messages):
        if kind == "delta":
            deltas.append(payload)
        elif kind == "error":
            break
    streamed = "".join(deltas)
    check(
        "F7 stream fails over before first visible token",
        streamed == "clean streamed reply" and not nr.reply_leak_category(streamed),
        f"streamed={streamed[:60]!r}",
    )


async def test_whatsapp_random():
    import fastpath
    import tools

    original_sub = tools._uia_subprocess
    try:
        # W1 pending + permission phrase -> exactly one listed contact
        tools._pending_contact.clear()
        tools.set_pending_contact("myntra", ["Myntra Shopping", "Myntra Care"], "hi")
        random.seed(7)
        intents = fastpath.match("anyone randomly send", None)
        check(
            "W1 anyone randomly send resolves pending",
            isinstance(intents, list)
            and len(intents) == 1
            and intents[0].tool == "pc_whatsapp_send"
            and intents[0].arguments.get("contact") in {"Myntra Shopping", "Myntra Care"}
            and intents[0].arguments.get("message") == "hi",
            f"intents={intents}",
        )

        # W2 Hinglish permission phrase
        tools._pending_contact.clear()
        tools.set_pending_contact("myntra", ["Myntra Shopping", "Myntra Care"], "hi")
        intents = fastpath.match("kisi ko bhi bhej do", None)
        check(
            "W2 kisi ko bhi bhej do resolves pending",
            isinstance(intents, list)
            and len(intents) == 1
            and intents[0].tool == "pc_whatsapp_send"
            and intents[0].arguments.get("contact") in {"Myntra Shopping", "Myntra Care"},
            f"intents={intents}",
        )

        # W3 no pending context -> no random pick, nothing sent
        tools._pending_contact.clear()
        intents = fastpath.match("anyone randomly send", None)
        check("W3 no pending -> no random pick", intents is None, f"intents={intents}")

        # W4 pick is always one of the listed candidates (fresh pending each time)
        picks = set()
        for _ in range(20):
            tools._pending_contact.clear()
            tools.set_pending_contact("myntra", ["Alpha One", "Beta Two"], "hello")
            picks.add(tools.resolve_random_contact())
        check(
            "W4 random pick only from listed candidates",
            picks == {"Alpha One", "Beta Two"},
            f"picks={picks}",
        )

        # W7 dispatch guard: random phrase with no pending -> clean refusal, no send
        called: list[dict] = []

        def fake_refuse(payload, timeout=40.0):
            called.append(payload)
            return {"ok": False, "message": "should not be reached"}

        tools._uia_subprocess = fake_refuse
        tools._SEND_LEDGER.clear()
        outcome = await tools.execute(
            "pc_whatsapp_send", {"contact": "anyone", "message": "hi"}, "t"
        )
        check(
            "W7 no pending -> refusal without executing",
            called == [] and not outcome.ok and "no pending contact" in outcome.content,
            f"calls={len(called)} content={outcome.content[:80]!r}",
        )

        # W8 dispatch guard: random phrase with pending -> resolves to a real candidate
        tools._pending_contact.clear()
        tools.set_pending_contact("myntra", ["Myntra Care", "Myntra Shopping"], "hi")

        def fake_ok(payload, timeout=40.0):
            called.append(payload)
            return {
                "ok": True,
                "sent": True,
                "message": "sent",
                "contact": payload.get("contact"),
            }

        tools._uia_subprocess = fake_ok
        outcome = await tools.execute(
            "pc_whatsapp_send", {"contact": "anyone randomly", "message": ""}, "t"
        )
        check(
            "W8 random phrase with pending -> one real contact",
            outcome.ok
            and len(called) == 1
            and called[0].get("contact") in {"Myntra Care", "Myntra Shopping"},
            f"contact={called[0].get('contact') if called else None} ok={outcome.ok}",
        )

        # W5 uncertain execution -> retry refuses to duplicate
        tools._SEND_LEDGER.clear()
        tools._pending_contact.clear()
        send_calls: list[dict] = []

        def uncertain_send(payload, timeout=40.0):
            send_calls.append(payload)
            # failure with NO step => happened at the send/verify stage
            return {"ok": False, "message": "send failed: verification crashed"}

        tools._uia_subprocess = uncertain_send
        first = await tools.execute(
            "pc_whatsapp_send", {"contact": "Ritik", "message": "hi"}, "t"
        )
        second = await tools.execute(
            "pc_whatsapp_send", {"contact": "Ritik", "message": "hi"}, "t"
        )
        second_payload = json.loads(second.content) if second.content.startswith("{") else {}
        check(
            "W5 retry after uncertain send never duplicates",
            len(send_calls) == 1
            and not first.ok
            and second_payload.get("already_sent") is True
            and "did not send it again" in second.content,
            f"send_calls={len(send_calls)} second={second.content[:80]!r}",
        )

        # W6 pre-send failure (with step) -> retry allowed, ambiguity stored
        tools._SEND_LEDGER.clear()
        tools._pending_contact.clear()
        pick_calls: list[dict] = []

        def ambiguous_pick(payload, timeout=40.0):
            pick_calls.append(payload)
            return {
                "ok": False,
                "message": "multiple contacts matched 'myntra': Myntra Care, Myntra Shopping",
                "status": "ambiguous",
                "step": "contact_pick",
                "candidates": ["Myntra Care", "Myntra Shopping"],
            }

        tools._uia_subprocess = ambiguous_pick
        await tools.execute("pc_whatsapp_send", {"contact": "myntra", "message": "hi"}, "t")
        await tools.execute("pc_whatsapp_send", {"contact": "myntra", "message": "hi"}, "t")
        check(
            "W6 pre-send failure is retryable and stores candidates",
            len(pick_calls) == 2
            and tools._pending_contact.get("candidates") == ["Myntra Care", "Myntra Shopping"]
            and tools._pending_contact.get("message") == "hi",
            f"pick_calls={len(pick_calls)} pending={dict(tools._pending_contact)}",
        )
    finally:
        tools._uia_subprocess = original_sub
        tools._pending_contact.clear()
        tools._SEND_LEDGER.clear()


async def main() -> None:
    await test_failover()
    await test_whatsapp_random()
    print(f"\n{PASS}/{PASS + FAIL} failover checks passed")
    if FAIL:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
