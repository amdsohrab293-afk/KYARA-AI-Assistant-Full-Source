from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

for _stream in (sys.stdout, sys.stderr):
    try:
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_PCWIN_SCRIPTS = (
    Path(__file__).resolve().parent
    / ".opencode"
    / "skills"
    / "pc-control"
    / "scripts"
)
if str(_PCWIN_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_PCWIN_SCRIPTS))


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
        from apps_auto import whatsapp_compose

        return asyncio.run(
            whatsapp_compose(
                str(payload.get("contact") or ""),
                str(payload.get("message") or ""),
                send=bool(payload.get("send")),
                menu_first=bool(payload.get("menu_first")),
            )
        )
    if action == "whatsapp_menu":
        from apps_auto import whatsapp_menu

        return asyncio.run(whatsapp_menu(str(payload.get("contact") or "")))
    if action == "whatsapp_search":
        from apps_auto import whatsapp_search

        return asyncio.run(
            whatsapp_search(
                str(payload.get("query") or ""),
                open_chat=bool(payload.get("open_chat")),
            )
        )
    if action == "whatsapp_save_contact":
        import uia

        return asyncio.run(
            uia.whatsapp_save_contact(
                str(payload.get("number") or ""),
                str(payload.get("name") or ""),
                float(payload.get("timeout") or 25.0),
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
    if action == "settings":
        from pcwin import settings_nav

        page = str(payload.get("page") or "")
        if page.lower() == "verify":
            return settings_nav.verify()
        return settings_nav.open_page(page)
    if action == "system":
        from pcwin import systemctl

        return systemctl.run_action(
            str(payload.get("system_action") or ""),
            payload.get("level"),
            payload.get("state"),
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
    if len(sys.argv) >= 2 and sys.argv[1] == "--serve":
        # Persistent worker: imports happen once, then each action is one
        # JSON-line request on stdin and one JSON-line response on stdout.
        # Cuts ~4-5s of interpreter+import overhead from every UIA tool call.
        for request_line in sys.stdin:
            request_line = request_line.strip()
            if not request_line:
                continue
            try:
                payload = json.loads(request_line)
            except json.JSONDecodeError as exc:
                print(json.dumps({"ok": False, "message": f"bad payload: {exc}"}), flush=True)
                continue
            try:
                result = _run(payload)
            except Exception as exc:
                import traceback
                traceback.print_exc(file=sys.stderr)
                result = {"ok": False, "message": f"{type(exc).__name__}: {exc}"}
            print(json.dumps(result, ensure_ascii=True), flush=True)
        return 0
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
        import traceback
        traceback.print_exc(file=sys.stderr)
        result = {"ok": False, "message": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
