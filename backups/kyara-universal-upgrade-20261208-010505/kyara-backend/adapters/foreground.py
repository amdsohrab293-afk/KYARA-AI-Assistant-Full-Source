"""Bring a CDP-managed browser window to the OS foreground (verified)."""

from __future__ import annotations

import ctypes
import time
from typing import Any


def _browser_pids(port: int) -> set[int]:
    try:
        from . import managed

        return set(managed.owner_pids(port))
    except Exception:
        return set()


def focus_browser_window(port: int, page_title: str = "") -> dict[str, Any]:
    """Raise the browser window showing ``page_title`` (or any window of the
    browser that owns ``port``) to the foreground; verify it got there."""
    u32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    pids = _browser_pids(port)
    needle = (page_title or "").strip().lower()
    best: dict[str, Any] | None = None
    fallback: dict[str, Any] | None = None

    def _walk():
        hwnd = 0
        results: list[dict[str, Any]] = []
        buf = ctypes.create_unicode_buffer(512)
        cls = ctypes.create_unicode_buffer(256)

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def cb(h, _l):
            nonlocal hwnd
            hwnd = h
            if not u32.IsWindowVisible(h):
                return True
            pid = ctypes.c_ulong()
            u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            u32.GetWindowTextW(h, buf, 512)
            u32.GetClassNameW(h, cls, 256)
            title = buf.value
            if not title or title.startswith(("Microsoft Text Input", "Settings")):
                return True
            results.append(
                {
                    "hwnd": int(h),
                    "pid": int(pid.value),
                    "title": title,
                    "cls": cls.value,
                    "iconic": bool(u32.IsIconic(h)),
                }
            )
            return True

        u32.EnumWindows(cb, None)
        return results

    try:
        windows = _walk()
    except Exception as exc:
        return {"ok": False, "message": f"window enum failed: {type(exc).__name__}: {exc}"}

    for w in windows:
        if w["pid"] in pids or w["cls"] in ("Chrome_WidgetWin_1",):
            title_l = w["title"].lower()
            if w["iconic"]:
                u32.ShowWindow(w["hwnd"], 9)
                time.sleep(0.2)
                w["iconic"] = bool(u32.IsIconic(w["hwnd"]))
            if needle and needle[:24] in title_l:
                best = w
                break
            if best is None and ("edge" in w["cls"].lower() or "chrome" in w["cls"].lower() or title_l.endswith(("microsoft edge", "google chrome"))):
                best = w
    if fallback is None and best is None:
        for w in windows:
            if w["pid"] in pids:
                best = w
                break
    if best is None:
        return {"ok": False, "message": "no browser window found to bring forward"}

    from .browser import focus_window

    brought = focus_window(best["hwnd"], 1.5)
    if brought:
        return {
            "ok": True,
            "message": f"brought {best['title'][:60]!r} to the foreground",
            "hwnd": best["hwnd"],
            "title": best["title"],
            "matched": "page title" if needle and needle[:24] in best["title"].lower() else "browser window",
        }
    return {
        "ok": False,
        "message": f"could not raise {best['title'][:60]!r} (focus refused)",
        "hwnd": best["hwnd"],
        "title": best["title"],
    }
