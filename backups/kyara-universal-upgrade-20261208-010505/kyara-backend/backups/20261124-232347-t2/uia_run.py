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
    if action in ("win_focus", "win_click", "win_type", "win_keys", "win_read", "win_controls", "win_locate"):
        import uia

        title = str(payload.get("title") or "")
        if not title and action in (
            "win_keys",
            "win_type",
            "win_read",
            "win_controls",
            "win_click",
            "win_locate",
        ):
            from adapters import desktop

            active = desktop._active_sync()
            title = str(active.get("title") or "")
            if not title:
                return {"ok": False, "message": "no active window to target"}
        if action == "win_focus":
            return asyncio.run(uia.focus(title, float(payload.get("timeout") or uia.DEFAULT_TIMEOUT)))
        if action == "win_click":
            return asyncio.run(
                uia.click(
                    title,
                    str(payload.get("name") or ""),
                    str(payload.get("kind") or "") or None,
                    float(payload.get("timeout") or uia.DEFAULT_TIMEOUT),
                )
            )
        if action == "win_type":
            return asyncio.run(
                uia.type_text(
                    title,
                    str(payload.get("text") or ""),
                    str(payload.get("name") or "") or None,
                    float(payload.get("timeout") or uia.DEFAULT_TIMEOUT),
                )
            )
        if action == "win_keys":
            return asyncio.run(
                uia.keys(title, str(payload.get("keys") or ""), float(payload.get("timeout") or uia.DEFAULT_TIMEOUT))
            )
        if action == "win_read":
            return asyncio.run(
                uia.read(title, int(payload.get("limit") or 40), float(payload.get("timeout") or uia.DEFAULT_TIMEOUT))
            )
        if action == "win_locate":
            return asyncio.run(
                uia.locate(
                    title,
                    str(payload.get("name") or ""),
                    str(payload.get("kind") or "") or None,
                    float(payload.get("timeout") or uia.DEFAULT_TIMEOUT),
                    int(payload.get("limit") or 20),
                )
            )
        return asyncio.run(
            uia.inspect(
                title,
                int(payload.get("depth") or 3),
                int(payload.get("limit") or 60),
                float(payload.get("timeout") or uia.DEFAULT_TIMEOUT),
            )
        )
    if action == "windows":
        import uia

        return asyncio.run(uia.windows(int(payload.get("limit") or 40)))
    if action == "win_wait":
        import uia

        return asyncio.run(
            uia.wait_for(
                str(payload.get("title") or ""),
                str(payload.get("name") or "") or None,
                float(payload.get("timeout") or uia.DEFAULT_TIMEOUT),
            )
        )
    if action in ("window_state", "active_window", "mouse"):
        from adapters import desktop

        if action == "active_window":
            return asyncio.run(desktop.active_window())
        if action == "window_state":
            title = str(payload.get("title") or "")
            if not title:
                active = desktop._active_sync()
                title = str(active.get("title") or "")
                if not title:
                    return {"ok": False, "message": "no active window to target"}
            return asyncio.run(
                desktop.window_state(
                    title,
                    str(payload.get("state") or ""),
                    float(payload.get("timeout") or desktop.DEFAULT_TIMEOUT),
                )
            )
        return asyncio.run(
            desktop.mouse(
                str(payload.get("mouse") or ""),
                payload.get("x"),
                payload.get("y"),
                int(payload.get("amount") or 3),
                payload.get("to_x"),
                payload.get("to_y"),
                window=str(payload.get("window") or ""),
                expect_hwnd=payload.get("expect_hwnd"),
                expect_rect=payload.get("expect_rect"),
                tolerance=int(payload.get("tolerance") or 8),
            )
        )
    if action == "screen_understand":
        import screen

        return screen.understand_local(
            str(payload.get("title") or ""),
            depth=int(payload.get("depth") or 3),
            limit=int(payload.get("limit") or 60),
            with_ocr=bool(payload.get("ocr")),
            timeout=float(payload.get("timeout") or 8.0),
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
