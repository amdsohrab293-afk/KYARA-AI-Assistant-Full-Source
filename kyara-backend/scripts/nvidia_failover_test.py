from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

import nvidia_router as nr
from config import settings


def reset() -> None:
    nr.router._build()
    for slot in nr.router._slots:
        slot.window.clear()
        slot.cooldown_until = 0.0
        slot.disabled = False
        slot.last_error = ""


class FakeResponse:
    def __init__(self, status: int, payload: dict | None = None, headers: dict | None = None) -> None:
        self.status_code = status
        self._payload = payload or {}
        self.headers = httpx.Headers(headers or {})
        self.text = json.dumps(self._payload)

    def json(self) -> dict:
        return self._payload


def install(script: dict[int, list[FakeResponse]]) -> list[int]:
    """script maps priority -> queue of responses; records which priorities were hit."""
    hits: list[int] = []
    queues = {k: list(v) for k, v in script.items()}

    class FakeClient:
        def __init__(self, *a, **k) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a) -> None:
            return None

        async def post(self, url, headers=None, json=None):
            model = (json or {}).get("model")
            priority = next(s.index for s in nr.router._slots if s.model_id == model)
            hits.append(priority)
            queue = queues.get(priority) or []
            return queue.pop(0) if queue else FakeResponse(200, {"choices": [{"message": {"content": f"ok{priority}"}}]})

    nr.httpx.AsyncClient = FakeClient
    return hits


async def scenario(name: str, script: dict[int, list[FakeResponse]], expect: str) -> bool:
    reset()
    hits = install(script)
    out = await nr.router.complete([{"role": "user", "content": "hi"}])
    ok = out["reply"] == expect and out["error"] is None
    print(f"{'PASS' if ok else 'FAIL'} {name}: hits={hits} reply={out['reply']!r} error={out['error']!r}")
    return ok


async def main() -> int:
    results: list[bool] = []
    r429 = lambda: FakeResponse(429, {"error": "rate"}, {"retry-after": "5"})
    results.append(await scenario("m1 429 -> m2", {1: [r429()]}, "ok2"))
    results.append(await scenario("m1,m2 429 -> m3", {1: [r429()], 2: [r429()]}, "ok3"))
    results.append(await scenario("m1,m2,m3 429 -> m4", {1: [r429()], 2: [r429()], 3: [r429()]}, "ok4"))
    results.append(await scenario("503 fails over", {1: [FakeResponse(503)]}, "ok2"))
    results.append(await scenario("504 fails over", {1: [FakeResponse(504)]}, "ok2"))

    reset()
    install({1: [FakeResponse(400, {"error": "bad"})]})
    out = await nr.router.complete([{"role": "user", "content": "hi"}])
    ok = out["error"] is not None and out["reply"] is None
    print(f"{'PASS' if ok else 'FAIL'} 400 does not fail over: error={out['error']!r}")
    results.append(ok)

    reset()
    install({1: [FakeResponse(401)]})
    out = await nr.router.complete([{"role": "user", "content": "hi"}])
    ok = out["reply"] == "ok2"
    print(f"{'PASS' if ok else 'FAIL'} 401 disables key and moves on: reply={out['reply']!r}")
    results.append(ok)

    reset()
    install({1: [r429()], 2: [r429()], 3: [r429()], 4: [r429()]})
    original = settings.nvidia_queue_timeout
    object.__setattr__(settings, "nvidia_queue_timeout", 0.5)
    try:
        out = await nr.router.complete([{"role": "user", "content": "hi"}])
    finally:
        object.__setattr__(settings, "nvidia_queue_timeout", original)
    ok = out["error"] == "all models unavailable"
    print(f"{'PASS' if ok else 'FAIL'} all four 429 -> bounded failure: error={out['error']!r}")
    results.append(ok)

    reset()
    install({1: [r429()], 2: [r429()], 3: [r429()], 4: [r429()]})
    out = await nr.router.complete([{"role": "user", "content": "hi"}])
    ok = out["error"] is None and out["reply"] is not None
    print(f"{'PASS' if ok else 'FAIL'} all four 429 -> waits then recovers: reply={out['reply']!r}")
    results.append(ok)

    reset()
    install({1: [r429()]})
    await nr.router.complete([{"role": "user", "content": "hi"}])
    slot1 = nr.router._slots[0]
    slot1.cooldown_until = 0.0
    hits = install({})
    out = await nr.router.complete([{"role": "user", "content": "hi"}])
    ok = hits and hits[0] == 1 and out["reply"] == "ok1"
    print(f"{'PASS' if ok else 'FAIL'} priority restored to model 1: hits={hits} reply={out['reply']!r}")
    results.append(ok)

    reset()
    install({})
    out = await asyncio.gather(*[nr.router.complete([{"role": "user", "content": f"c{i}"}]) for i in range(6)])
    ok = all(r["error"] is None for r in out)
    print(f"{'PASS' if ok else 'FAIL'} 6 concurrent requests: {sum(1 for r in out if r['error'] is None)}/6 ok")
    results.append(ok)

    print(f"\n{sum(results)}/{len(results)} scenarios passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
