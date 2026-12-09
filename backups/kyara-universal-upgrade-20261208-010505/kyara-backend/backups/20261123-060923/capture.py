from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .util import fail, ok, require_windows


def screenshot(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    from PIL import ImageGrab

    target = Path(args[0]).expanduser() if args else Path(os.environ.get("TEMP", ".")) / "kyara-screenshot.png"
    if ctx.get("dry_run"):
        return ok(f"dry-run: would capture screen to {target}", path=str(target), dry_run=True)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        image = ImageGrab.grab()
        image.save(target)
    except Exception as exc:
        return fail(f"screenshot failed: {exc}")
    size = target.stat().st_size
    return ok(
        f"screenshot {image.width}x{image.height} saved to {target} ({size} bytes)",
        path=str(target),
        width=image.width,
        height=image.height,
        bytes=size,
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
