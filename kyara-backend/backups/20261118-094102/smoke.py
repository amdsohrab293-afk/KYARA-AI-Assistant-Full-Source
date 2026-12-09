from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

BASE = os.environ.get("KYARA_BASE_URL", "http://127.0.0.1:8787")
TIMEOUT = 180
FAILURES: list[str] = []


def report(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" - {detail}" if detail else ""))
    if not ok:
        FAILURES.append(name)


def request(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw
    except (urllib.error.URLError, OSError) as exc:
        return 0, str(exc)


def brief(value: Any, limit: int = 200) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text[:limit]


def main() -> int:
    status, health = request("GET", "/health")
    report(
        "GET /health",
        status == 200 and isinstance(health, dict) and health.get("ok") is True,
        brief(health),
    )

    status, first = request(
        "POST",
        "/api/chat",
        {"message": "Reply with exactly: PONG", "session": "smoke", "new": True},
    )
    first_reply = str(first.get("reply", "")) if isinstance(first, dict) else ""
    report(
        "POST /api/chat new conversation expects PONG",
        status == 200 and "PONG" in first_reply.upper(),
        brief(first),
    )

    status, second = request(
        "POST",
        "/api/chat",
        {"message": "What word did you just say? One word.", "session": "smoke"},
    )
    second_reply = str(second.get("reply", "")) if isinstance(second, dict) else ""
    report(
        "POST /api/chat same conversation remembers PONG",
        status == 200 and "PONG" in second_reply.upper(),
        brief(second),
    )

    status, models = request("GET", "/api/models")
    free = models.get("free") if isinstance(models, dict) else None
    report(
        "GET /api/models has at least one opencode/ free model",
        status == 200 and isinstance(free, list) and len(free) > 0,
        f"{len(free)} free models" if isinstance(free, list) else brief(models),
    )

    status, skills = request("GET", "/api/skills")
    report(
        "GET /api/skills",
        status == 200 and isinstance(skills, list),
        f"{len(skills)} skills" if isinstance(skills, list) else brief(skills),
    )

    if FAILURES:
        print(f"\nFAILED: {len(FAILURES)} check(s): {', '.join(FAILURES)}")
        return 1
    print("\nALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
