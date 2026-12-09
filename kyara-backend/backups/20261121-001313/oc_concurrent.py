from __future__ import annotations

import asyncio
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import opencode_client as oc


async def one(index: int, session: str | None) -> tuple[int, str, str | None]:
    result = await oc.ask("Reply with only: OK", session_id=session)
    return index, (result.get("reply") or "").strip(), result.get("error")


async def main() -> int:
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    shared = sys.argv[2] if len(sys.argv) > 2 else "shared"
    session = None
    if shared == "shared":
        first = await oc.ask("Reply with only: OK")
        session = first.get("session_id")
        print(f"shared session: {session}", flush=True)
    print(f"=== {count} concurrent, session={shared} ===", flush=True)
    results = await asyncio.gather(*(one(i, session) for i in range(1, count + 1)))
    ok = 0
    for index, reply, error in sorted(results):
        good = reply == "OK" and not error
        ok += 1 if good else 0
        print(f"{index:02d} reply={reply[:20]!r} error={str(error)[:80]!r}", flush=True)
    print(f"concurrent: {ok}/{count} passed", flush=True)
    return 0 if ok == count else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
