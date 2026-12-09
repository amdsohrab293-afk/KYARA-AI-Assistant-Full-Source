from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .util import fail, ok, require_windows


def _window_bbox(title: str) -> dict[str, Any]:
    """Resolve a window title to a validated screen rectangle."""
    import uiautomation as auto

    window = None
    try:
        candidate = auto.WindowControl(searchDepth=1, Name=title)
        if candidate.Exists(1, 0.3):
            window = candidate
    except Exception:
        window = None
    if window is None:
        try:
            for child in auto.GetRootControl().GetChildren():
                try:
                    if title.lower() in (child.Name or "").lower():
                        window = child
                        break
                except Exception:
                    continue
        except Exception:
            window = None
    if window is None:
        return {"ok": False, "error": f"no window matching {title!r}"}
    try:
        box = window.BoundingRectangle
        left, top = int(box.left), int(box.top)
        right, bottom = int(box.right), int(box.bottom)
    except Exception as exc:
        return {"ok": False, "error": f"window rectangle unreadable: {exc}"}
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        return {"ok": False, "error": "window has no usable rectangle"}
    if left < -32768 or top < -32768 or right > 32767 or bottom > 32767:
        return {"ok": False, "error": "window rectangle out of screen bounds"}
    return {
        "ok": True,
        "bbox": (left, top, right, bottom),
        "left": left,
        "top": top,
        "width": width,
        "height": height,
        "title": (window.Name or "")[:80],
    }


def screenshot(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    from PIL import ImageGrab

    window = ""
    rest: list[str] = []
    index = 0
    while index < len(args):
        token = args[index]
        if token.startswith("--window="):
            window = token.split("=", 1)[1]
        elif token == "--window" and index + 1 < len(args):
            window = args[index + 1]
            index += 1
        else:
            rest.append(token)
        index += 1

    target = Path(rest[0]).expanduser() if rest else Path(os.environ.get("TEMP", ".")) / "kyara-screenshot.png"
    if ctx.get("dry_run"):
        return ok(f"dry-run: would capture screen to {target}", path=str(target), dry_run=True)

    box = None
    meta: dict[str, Any] = {}
    if window:
        found = _window_bbox(window)
        if not found.get("ok"):
            return fail(str(found.get("error") or "window capture failed"))
        box = found["bbox"]
        meta = {
            "window": found["title"],
            "offset_x": found["left"],
            "offset_y": found["top"],
        }
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        image = ImageGrab.grab(bbox=box) if box else ImageGrab.grab()
        image.save(target)
    except Exception as exc:
        return fail(f"screenshot failed: {exc}")
    size = target.stat().st_size
    label = "window" if box else "screen"
    return ok(
        f"{label} screenshot {image.width}x{image.height} saved to {target} ({size} bytes)",
        path=str(target),
        width=image.width,
        height=image.height,
        bytes=size,
        scope=label,
        **meta,
    )


def clipboard(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    if not args:
        return fail("usage: clipboard get|set TEXT")
    action = args[0].lower()
    import win32clipboard
    import win32con

    if action == "get":
        try:
            win32clipboard.OpenClipboard()
            try:
                if not win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                    return ok("clipboard holds no text", text=None)
                text = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
            finally:
                win32clipboard.CloseClipboard()
        except Exception as exc:
            return fail(f"clipboard get failed: {exc}")
        return ok(f"clipboard: {text}", text=text)
    if action == "set":
        if not args[1:]:
            return fail("usage: clipboard set TEXT")
        text = " ".join(args[1:])
        if ctx.get("dry_run"):
            return ok(f"dry-run: would set clipboard to {text!r}", text=text, dry_run=True)
        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardText(text, win32con.CF_UNICODETEXT)
            finally:
                win32clipboard.CloseClipboard()
        except Exception as exc:
            return fail(f"clipboard set failed: {exc}")
        return ok(f"clipboard set to {text!r}", text=text)
    return fail(f"unknown clipboard action {action!r}")
