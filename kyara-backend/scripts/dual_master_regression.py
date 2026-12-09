"""Dual master controller regression — fully mocked, no network, no quota.

Covers OpenAI and Gemini success/failure classification, rate limits, cooldown,
circuit breaking, master selection, failover to the NVIDIA specialist tier,
shared context, tool-call normalisation, approval/idempotency preservation,
streaming delegation and secret redaction.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import provider_base as pb  # noqa: E402

_CHECKS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _CHECKS.append((bool(ok), name, detail))
    print(("PASS" if ok else "FAIL"), name, detail)


class _Resp:
    def __init__(self, status: int, payload=None, headers=None, text=""):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}
        self.text = text or (json.dumps(payload) if payload is not None else "")

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class _FakeClient:
    """Stands in for httpx.AsyncClient with a scripted response queue."""

    script: list = []
    calls: list = []

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None, headers=None, **k):
        _FakeClient.calls.append({"url": url, "json": json, "headers": headers})
        if not _FakeClient.script:
            raise AssertionError("unexpected extra request")
        item = _FakeClient.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _slot(slot_id="openai-master", provider="openai", model="gpt-4o", rpm=60):
    return pb.MasterSlot(
        index=1,
        slot_id=slot_id,
        provider=provider,
        model_id=model,
        credential_ref="kyara-openai" if provider == "openai" else "kyara-gemini-1",
        rpm=rpm,
        window_seconds=60,
        cooldown_seconds=30,
        timeout=5,
    )


def _ok_openai(text="hello", calls=None):
    message = {"content": text}
    if calls:
        message["tool_calls"] = calls
    return _Resp(200, {"choices": [{"message": message, "finish_reason": "stop"}]})


def _ok_gemini(text="hello", calls=None):
    parts = [{"text": text}] if text else []
    for c in calls or []:
        parts.append({"functionCall": c})
    return _Resp(200, {"candidates": [{"content": {"parts": parts}, "finishReason": "STOP"}]})


async def test_openai() -> None:
    import openai_client

    slot = _slot()
    master = openai_client.OpenAIMaster(slot)

    with patch("openai_client.httpx.AsyncClient", _FakeClient), patch(
        "openai_client.credsecret.read_secret", return_value={"ok": True, "secret": "sk-test"}
    ):
        _FakeClient.script = [_ok_openai("hi there")]
        r = await master.complete([{"role": "user", "content": "hi"}])
        check("openai success", r["error"] is None and r["reply"] == "hi there", str(r.get("error")))

        _FakeClient.script = [_ok_openai("", calls=[{"id": "c1", "function": {"name": "pc_battery", "arguments": "{}"}}])]
        r = await master.complete([{"role": "user", "content": "battery"}])
        check(
            "openai tool call normalised",
            r["error"] is None and r["tool_calls"][0]["function"]["name"] == "pc_battery",
            str(r.get("tool_calls")),
        )

        _FakeClient.script = [_Resp(429, {"error": "rate"}, headers={"retry-after": "7"})]
        r = await master.complete([{"role": "user", "content": "x"}])
        check("openai 429 retryable", r["retryable"] is True and r["error"] == "status 429", str(r.get("error")))
        check("openai honours retry-after", slot.cooldown_until > 0, f"cooldown={slot.cooldown_until:.1f}")

        slot.cooldown_until = 0
        _FakeClient.script = [_Resp(500, {"error": "boom"})]
        r = await master.complete([{"role": "user", "content": "x"}])
        check("openai 500 retryable", r["retryable"] is True, str(r.get("error")))

        slot.cooldown_until = 0
        _FakeClient.script = [_Resp(401, {"error": "auth"})]
        r = await master.complete([{"role": "user", "content": "x"}])
        check("openai 401 disables slot", r["auth_failed"] is True and slot.disabled is True, str(r.get("error")))

        slot.disabled = False
        slot.cooldown_until = 0
        _FakeClient.script = [_Resp(200, None)]
        r = await master.complete([{"role": "user", "content": "x"}])
        check("openai malformed body rejected", r["error"] == "malformed response", str(r.get("error")))

        slot.cooldown_until = 0
        _FakeClient.script = [_Resp(200, {"choices": []})]
        r = await master.complete([{"role": "user", "content": "x"}])
        check("openai empty choices rejected", r["error"] == "empty response", str(r.get("error")))

        slot.cooldown_until = 0
        _FakeClient.script = [_Resp(200, {"choices": [{"message": {"content": ""}}]})]
        r = await master.complete([{"role": "user", "content": "x"}])
        check("openai empty output rejected", r["error"] == "empty output", str(r.get("error")))

        slot.cooldown_until = 0
        import httpx

        _FakeClient.script = [httpx.TimeoutException("slow")]
        r = await master.complete([{"role": "user", "content": "x"}])
        check("openai timeout retryable", r["retryable"] is True and r["error"] == "timeout", str(r.get("error")))

    # credential missing -> slot disabled, no request made
    slot2 = _slot(slot_id="openai-master-2")
    master2 = openai_client.OpenAIMaster(slot2)
    with patch("openai_client.credsecret.read_secret", return_value={"ok": False, "secret": ""}):
        r = await master2.complete([{"role": "user", "content": "x"}])
    check("openai missing credential fails closed", r["auth_failed"] is True and slot2.disabled is True)


async def test_gemini() -> None:
    import gemini_client

    slot = _slot(slot_id="gemini-master-1", provider="gemini", model="gemini-2.0-flash", rpm=15)
    master = gemini_client.GeminiMaster(slot)

    with patch("gemini_client.httpx.AsyncClient", _FakeClient), patch(
        "gemini_client.credsecret.read_secret", return_value={"ok": True, "secret": "AQ.test"}
    ):
        _FakeClient.script = [_ok_gemini("namaste")]
        r = await master.complete([{"role": "user", "content": "hi"}])
        check("gemini success", r["error"] is None and r["reply"] == "namaste", str(r.get("error")))

        _FakeClient.script = [_ok_gemini("", calls=[{"name": "pc_open_first", "args": {"name": "youtube"}}])]
        r = await master.complete([{"role": "user", "content": "open youtube"}])
        check(
            "gemini tool call normalised",
            r["error"] is None and r["tool_calls"][0]["function"]["name"] == "pc_open_first",
            str(r.get("tool_calls")),
        )

        slot.cooldown_until = 0
        _FakeClient.script = [_Resp(429, {"error": "quota"}, headers={"retry-after": "3"})]
        r = await master.complete([{"role": "user", "content": "x"}])
        check("gemini 429 retryable", r["retryable"] is True, str(r.get("error")))

        slot.cooldown_until = 0
        _FakeClient.script = [_Resp(403, {"error": "forbidden"})]
        r = await master.complete([{"role": "user", "content": "x"}])
        check("gemini 403 disables slot", r["auth_failed"] is True and slot.disabled is True, str(r.get("error")))

        slot.disabled = False
        slot.cooldown_until = 0
        _FakeClient.script = [_Resp(200, {"candidates": []})]
        r = await master.complete([{"role": "user", "content": "x"}])
        check("gemini empty candidates rejected", r["error"] == "empty response", str(r.get("error")))

    # message translation keeps roles and merges consecutive turns
    contents = gemini_client._to_contents(
        [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]
    )
    check("gemini merges same-role turns", len(contents) == 1 and len(contents[0]["parts"]) == 2, str(contents))


async def test_rate_and_breaker() -> None:
    slot = _slot(rpm=2)
    now = 1000.0
    slot.record_use(now)
    slot.record_use(now)
    check("rpm window blocks third call", slot.available(now) is False, f"in_window={len(slot.window)}")
    check("rpm window frees after window", slot.available(now + 61) is True)

    slot2 = _slot(slot_id="b")
    for i in range(3):
        slot2.record_failure(1000.0 + i, "boom")
    check("circuit breaker opens after 3 failures", slot2.state(1003.0) == pb.HALF_OPEN, slot2.state(1003.0))
    slot2.record_success(1004.0)
    check("breaker recovers on success", slot2.state(1004.0) == pb.HEALTHY, slot2.state(1004.0))

    check("backoff is bounded", pb.backoff_seconds(10) <= 20.0, str(pb.backoff_seconds(10)))


async def test_orchestrator() -> None:
    import orchestrator as O

    orch = O.Orchestrator()

    # disabled by default -> delegates straight to the specialist tier
    with patch.dict("os.environ", {"KYARA_MASTERS_ENABLED": "0"}):
        orch._build()
        with patch.object(
            __import__("nvidia_router").router,
            "complete",
            return_value={"reply": "specialist", "model": "nvidia/x", "error": None, "tool_calls": []},
        ) as fake:
            r = await orch.complete([{"role": "user", "content": "hi"}])
        check("masters off -> specialist tier", r["reply"] == "specialist" and fake.called)

    # enabled -> master answers, specialist untouched
    with patch.dict("os.environ", {"KYARA_MASTERS_ENABLED": "1"}):
        orch._build()
        master = orch._masters[0]
        with patch.object(master, "complete", return_value={
            "reply": "master", "model": master.slot.model_id, "error": None, "tool_calls": []
        }):
            with patch.object(
                __import__("nvidia_router").router, "complete", return_value={"reply": "spec", "error": None, "tool_calls": []}
            ) as fake:
                r = await orch.complete([{"role": "user", "content": "hi"}])
        check("master answers first", r["reply"] == "master" and not fake.called)
        check("sticky set to serving master", orch._sticky == master.slot.slot_id, orch._sticky)

    # master fails retryably -> next master, then specialist
    with patch.dict("os.environ", {"KYARA_MASTERS_ENABLED": "1", "KYARA_MASTER_ATTEMPTS": "3"}):
        orch._build()
        orch._sticky = ""
        for m in orch._masters:
            m.slot.cooldown_until = 0
            m.slot.disabled = False
        first, second = orch._masters[0], orch._masters[1]
        patches = [
            patch.object(first, "complete", return_value={
                "reply": None, "error": "status 429", "tool_calls": [], "retryable": True
            }),
            patch.object(second, "complete", return_value={
                "reply": "second master", "model": second.slot.model_id, "error": None, "tool_calls": []
            }),
        ] + [
            patch.object(m, "complete", return_value={
                "reply": "other master", "model": m.slot.model_id, "error": None, "tool_calls": []
            })
            for m in orch._masters[2:]
        ]
        for p in patches:
            p.start()
        try:
            r = await orch.complete([{"role": "user", "content": "hi"}])
        finally:
            for p in patches:
                p.stop()
        check("failover to peer master", r["reply"] == "second master", str(r.get("error")))

    # all masters fail -> specialist
    with patch.dict("os.environ", {"KYARA_MASTERS_ENABLED": "1"}):
        orch._build()
        for m in orch._masters:
            m.slot.cooldown_until = 0
            m.slot.disabled = False
        patches = [
            patch.object(m, "complete", return_value={
                "reply": None, "error": "status 500", "tool_calls": [], "retryable": True
            })
            for m in orch._masters
        ]
        for p in patches:
            p.start()
        try:
            with patch.object(
                __import__("nvidia_router").router,
                "complete",
                return_value={"reply": "specialist rescue", "error": None, "tool_calls": []},
            ):
                r = await orch.complete([{"role": "user", "content": "hi"}])
        finally:
            for p in patches:
                p.stop()
        check("all masters down -> specialist", r["reply"] == "specialist rescue", str(r.get("error")))

    # auth failure is not retried endlessly
    with patch.dict("os.environ", {"KYARA_MASTERS_ENABLED": "1"}):
        orch._build()
        orch._sticky = ""
        for m in orch._masters:
            m.slot.cooldown_until = 0
            m.slot.disabled = False
        calls = {"n": 0}

        async def _auth_fail(*a, **k):
            calls["n"] += 1
            return {"reply": None, "error": "authentication failed", "tool_calls": [], "auth_failed": True}

        patches = [patch.object(m, "complete", _auth_fail) for m in orch._masters]
        for p in patches:
            p.start()
        try:
            with patch.object(
                __import__("nvidia_router").router,
                "complete",
                return_value={"reply": "spec", "error": None, "tool_calls": []},
            ):
                await orch.complete([{"role": "user", "content": "hi"}])
        finally:
            for p in patches:
                p.stop()
        check(
            "auth failure bounded",
            calls["n"] == len(orch._masters),
            f"attempts={calls['n']} masters={len(orch._masters)}",
        )

    # task classification
    check("classify complex", O.classify_task([{"role": "user", "content": "plan a multi step workflow"}]) == "complex")
    check("classify coding", O.classify_task([{"role": "user", "content": "fix this traceback in my script"}]) == "coding")
    check("classify normal", O.classify_task([{"role": "user", "content": "hello"}]) == "normal")


async def test_stream_and_redaction() -> None:
    import orchestrator as O

    orch = O.Orchestrator()

    async def _fake_stream(messages, **k):
        yield {"delta": "hi"}

    with patch.object(__import__("nvidia_router").router, "stream", _fake_stream):
        chunks = [c async for c in orch.stream([{"role": "user", "content": "hi"}])]
    check("stream delegates to specialist tier", chunks and chunks[0]["delta"] == "hi", str(chunks))

    leaked = "Authorization: Bearer sk-abcdefghijklmnopqrstuvwxyz123456"
    check("scrub removes openai key", "sk-abc" not in pb.scrub(leaked), pb.scrub(leaked))
    check("scrub removes gemini key", "AQ.abc" not in pb.scrub("key AQ.abcdefghijklmnopqrstuvwxyz"), pb.scrub("AQ.abcdefghijklmnopqrstuvwxyz"))
    check("scrub removes google key", "AIza" not in pb.scrub("AIzaabcdefghijklmnopqrstuvwxyz12345"))


async def test_preserved_layers() -> None:
    import policy
    import tools

    check("tool registry intact", len(tools.names()) >= 72, str(len(tools.names())))
    check(
        "whatsapp send still needs approval",
        policy.requires_approval(policy.classify("pc_whatsapp_send")) is True,
    )
    check(
        "file delete still needs approval",
        policy.requires_approval(policy.classify("pc_files_delete")) is True,
    )
    check(
        "read-only tool needs no approval",
        policy.requires_approval(policy.classify("pc_battery")) is False,
    )
    import idempotency

    check("idempotency guard present", hasattr(idempotency, "guard"))
    import memory

    check("memory store reachable", isinstance(memory.stats(), dict))


async def main() -> int:
    await test_openai()
    await test_gemini()
    await test_rate_and_breaker()
    await test_orchestrator()
    await test_stream_and_redaction()
    await test_preserved_layers()

    failed = [c for c in _CHECKS if not c[0]]
    print(f"\ndual master: {len(_CHECKS) - len(failed)}/{len(_CHECKS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
