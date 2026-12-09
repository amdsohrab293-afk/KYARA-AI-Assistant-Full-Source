from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import settings

VERDICT = {
    200: "OK",
    400: "BAD REQUEST",
    401: "INVALID KEY",
    402: "BILLING",
    403: "UNAUTHORIZED",
    404: "MODEL NOT FOUND",
    429: "RATE LIMITED",
}


def probe(model: str, key: str) -> tuple[int, str]:
    body = json.dumps(
        {"model": model, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 4}
    ).encode()
    request = urllib.request.Request(
        f"{settings.nvidia_base_url}/chat/completions",
        data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, ""
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = json.loads(exc.read().decode("utf-8", "replace")).get("detail") or ""
        except Exception:
            pass
        return exc.code, str(detail)[:80]
    except Exception as exc:
        return 0, type(exc).__name__


def main() -> int:
    rows = []
    for index in (1, 2, 3, 4):
        key = getattr(settings, f"nvidia_key_{index}")
        model = getattr(settings, f"nvidia_model_{index}")
        if not key:
            rows.append((index, model, 0, "NO KEY", ""))
            print(f"[{index}] {model:<40} NO KEY")
            continue
        status, detail = probe(model, key)
        verdict = VERDICT.get(status, f"HTTP {status}" if status else "NETWORK")
        rows.append((index, model, status, verdict, detail))
        print(f"[{index}] {model:<40} {verdict:<16} {detail}")
    ok = sum(1 for row in rows if row[2] == 200)
    print(f"\n{ok}/4 keys valid for their assigned model")
    return 0 if ok == 4 else 1


if __name__ == "__main__":
    raise SystemExit(main())
