from __future__ import annotations

import asyncio
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import opencode_client as oc


async def run(label: str, reuse_session: bool, count: int = 10) -> int:
    print(f"=== {label} ===", flush=True)
    session = None
    ok = 0
    for index in range(1, count + 1):
        result = await oc.ask("Reply with only: OK", session_id=session)
        reply = (result.get("reply") or "").strip()
        error = result.get("error")
        if reuse_session and result.get("session_id"):
            session = result["session_id"]
        good = reply == "OK" and not error
        ok += 1 if good else 0
        print(
            f"{index:02d} reply={reply[:20]!r} error={str(error)[:70]!r} session={session}",
            flush=True,
        )
    print(f"{label}: {ok}/{count} passed", flush=True)
    return ok


async def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "reuse"
    if mode == "reuse":
        ok = await run("same session reused", True)
    elif mode == "fresh":
        ok = await run("fresh session each time", False)
    else:
        ok = await run("same session reused", True)
    return 0 if ok == 10 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
