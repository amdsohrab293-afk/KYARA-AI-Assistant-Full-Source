from __future__ import annotations

import asyncio
import json
import sys
from typing import Any


def _run(payload: dict[str, Any]) -> dict[str, Any]:
    import apps_auto

    action = str(payload.get("action") or "")
    if action == "youtube_play":
        return asyncio.run(
            apps_auto.youtube_play(
                str(payload.get("query") or ""),
                browser=str(payload.get("browser") or ""),
            )
        )
    if action == "whatsapp_compose":
        return asyncio.run(
            apps_auto.whatsapp_compose(
                str(payload.get("contact") or ""),
                str(payload.get("message") or ""),
                send=bool(payload.get("send")),
            )
        )
    if action == "scroll":
        import uia

        return asyncio.run(
            uia.scroll(
                str(payload.get("title") or ""),
                str(payload.get("direction") or "down"),
                int(payload.get("steps") or 3),
                float(payload.get("delay") or 0.6),
            )
        )
    return {"ok": False, "message": f"unknown automation action {action!r}"}


def main() -> int:
    if len(sys.argv) < 2:
        print(json.dumps({"ok": False, "message": "missing payload"}))
        return 2
    try:
        payload = json.loads(sys.argv[1])
    except json.JSONDecodeError as exc:
        print(json.dumps({"ok": False, "message": f"bad payload: {exc}"}))
        return 2
    try:
        result = _run(payload)
    except Exception as exc:
        result = {"ok": False, "message": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
