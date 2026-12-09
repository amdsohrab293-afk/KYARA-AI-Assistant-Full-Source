"""Approval broker verification: approve once, deny, timeout, duplicate.

Runs against the real broker in-process and the real HTTP endpoints.
"""

from __future__ import annotations

import asyncio
import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import approval  # noqa: E402


async def broker_checks() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    broker = approval.ApprovalBroker()

    token = await broker.request("pc_whatsapp_send", {"to": "A", "message": "hi"}, "send a message")
    waiter = asyncio.create_task(broker.wait(token, timeout=5))
    await asyncio.sleep(0.05)
    first = await broker.resolve(token, True)
    approved = await waiter
    results.append(("approve resolves the waiter", first and approved is True, f"{first}/{approved}"))

    again = await broker.resolve(token, True)
    results.append(("duplicate approval is rejected", again is False, str(again)))

    token2 = await broker.request("pc_whatsapp_send", {"to": "B"}, "send a message")
    waiter2 = asyncio.create_task(broker.wait(token2, timeout=5))
    await asyncio.sleep(0.05)
    denied = await broker.resolve(token2, False)
    outcome = await waiter2
    results.append(("deny resolves to False", denied and outcome is False, f"{denied}/{outcome}"))

    token3 = await broker.request("pc_whatsapp_send", {"to": "C"}, "send a message")
    timed_out = await broker.wait(token3, timeout=0.3)
    results.append(("timeout never approves", timed_out is False, str(timed_out)))

    token4 = await broker.request("pc_whatsapp_send", {"to": "D"}, "send a message")
    pending = broker.pending()
    results.append(
        ("pending lists the waiting action",
         any(item["token"] == token4 for item in pending),
         f"{len(pending)} pending"),
    )
    await broker.resolve(token4, False)
    results.append(
        ("resolved action leaves the queue",
         not any(item["token"] == token4 for item in broker.pending()),
         "cleared"),
    )
    return results


def http_checks(base: str) -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    with urllib.request.urlopen(f"{base}/api/tools/pending", timeout=15) as response:
        payload = json.load(response)
    results.append(("GET /api/tools/pending returns a list",
                    isinstance(payload.get("pending"), list),
                    str(payload)[:50]))

    body = json.dumps({"token": "does-not-exist", "approved": True}).encode()
    request = urllib.request.Request(
        f"{base}/api/tools/approve",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        payload = json.load(response)
    results.append(("unknown token is refused",
                    payload.get("ok") is False,
                    str(payload)[:60]))
    return results


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8802"
    results = asyncio.run(broker_checks()) + http_checks(base)
    failed = 0
    for name, ok, detail in results:
        if not ok:
            failed += 1
        print(f"{'PASS' if ok else 'FAIL'} {name} - {detail}")
    print(f"\n{len(results) - failed}/{len(results)} approval checks passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
