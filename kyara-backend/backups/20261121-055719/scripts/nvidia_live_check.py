from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import nvidia_router as nr


async def main() -> int:
    router = nr.router
    results: list[tuple[str, bool, str]] = []

    def record(name: str, ok: bool, detail: str) -> None:
        results.append((name, ok, detail))
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}")

    started = time.time()
    out = await router.complete([{"role": "user", "content": "Reply with only: PRIMARY OK"}])
    record("model 1 primary", out["error"] is None and "PRIMARY" in (out["reply"] or ""),
           f"{out['reply']!r} in {round(time.time() - started, 1)}s")

    await router._penalise(router._slots[0], 90, "test 429")
    started = time.time()
    out = await router.complete([{"role": "user", "content": "Reply with only: SECOND OK"}])
    record("failover to model 2", out["error"] is None and "SECOND" in (out["reply"] or ""),
           f"{out['reply']!r} in {round(time.time() - started, 1)}s")

    parts: list[str] = []
    kinds: list[str] = []
    async for kind, value in router.stream([{"role": "user", "content": "Count 1 to 4, comma separated."}]):
        kinds.append(kind)
        if kind == "delta":
            parts.append(value)
    text = "".join(parts)
    record("streaming", "delta" in kinds and "done" in kinds and bool(text.strip()),
           f"kinds={kinds} text={text[:40]!r}")

    first = await router.complete([{"role": "user", "content": "Reply with only: DEDUPE"}], dedupe_key="tool-x")
    second = await router.complete([{"role": "user", "content": "Reply with only: DEDUPE"}], dedupe_key="tool-x")
    record("dedupe", first["reply"] == second["reply"] and first["reply"] is not None,
           f"{first['reply']!r} == {second['reply']!r}")

    tools = [{
        "type": "function",
        "function": {
            "name": "get_time",
            "description": "Return the current time",
            "parameters": {"type": "object", "properties": {}},
        },
    }]
    out = await router.complete(
        [{"role": "user", "content": "Call the get_time tool."}], tools=tools, tool_choice="auto"
    )
    record("tool calling", out["error"] is None, f"tool_calls={len(out['tool_calls'])}")

    async def one(index: int) -> bool:
        result = await router.complete([{"role": "user", "content": f"Reply with only: C{index}"}])
        return result["error"] is None

    outcomes = await asyncio.gather(*(one(i) for i in range(6)))
    record("concurrency", all(outcomes), f"{sum(outcomes)}/6 ok")

    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n{passed}/{len(results)} live checks passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
