from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

import nvidia_router as nr
from config import settings

PRIMARY = settings.nvidia_model_1
SECONDARY = settings.nvidia_model_2
SEQUENCE: list[str] = []
_real_post = httpx.AsyncClient.post


async def patched_post(self, url, *args, **kwargs):
    body = kwargs.get("json") or {}
    model = body.get("model")
    SEQUENCE.append(model)
    if model == PRIMARY:
        request = httpx.Request("POST", url)
        return httpx.Response(
            503,
            headers={"retry-after": "1"},
            json={"error": {"message": "simulated 503 for failover test"}},
            request=request,
        )
    return await _real_post(self, url, *args, **kwargs)


async def main() -> int:
    print(f"primary   : {PRIMARY}")
    print(f"secondary : {SECONDARY}")
    httpx.AsyncClient.post = patched_post
    try:
        result = await nr.router.complete(
            [{"role": "user", "content": "Reply with only: FAILOVER OK"}]
        )
    finally:
        httpx.AsyncClient.post = _real_post

    print(f"sequence  : {SEQUENCE}")
    print(f"reply     : {result['reply']!r}")
    print(f"served_by : {result['model']}")
    print(f"error     : {result['error']}")

    ok_primary_hit = bool(SEQUENCE) and SEQUENCE[0] == PRIMARY
    ok_secondary_hit = SECONDARY in SEQUENCE
    ok_reply = bool(result["reply"]) and result["error"] is None
    ok_served_by_secondary = result["model"] == SECONDARY

    print("")
    print(f"{'PASS' if ok_primary_hit else 'FAIL'} primary attempted first")
    print(f"{'PASS' if ok_secondary_hit else 'FAIL'} fell over to secondary")
    print(f"{'PASS' if ok_served_by_secondary else 'FAIL'} secondary generated the reply")
    print(f"{'PASS' if ok_reply else 'FAIL'} reply non-empty, no error")

    Path(__file__).resolve().parent.joinpath("failover_result.json").write_text(
        json.dumps(
            {
                "sequence": SEQUENCE,
                "reply": result["reply"],
                "served_by": result["model"],
                "error": result["error"],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return 0 if all([ok_primary_hit, ok_secondary_hit, ok_reply, ok_served_by_secondary]) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
