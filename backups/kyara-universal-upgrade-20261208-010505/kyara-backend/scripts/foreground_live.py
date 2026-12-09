"""Live Windows foreground verification for Kyara app launching.

Drives the real /api/chat pipeline and measures the actual foreground window
before and after each request. No mocks.
"""

from __future__ import annotations

import ctypes
import json
import sys
import time
import urllib.request

u32 = ctypes.windll.user32
k32 = ctypes.windll.kernel32


def foreground() -> dict:
    hwnd = int(u32.GetForegroundWindow() or 0)
    pid = ctypes.c_ulong()
    u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    title = ctypes.create_unicode_buffer(256)
    u32.GetWindowTextW(hwnd, title, 256)
    return {"hwnd": hwnd, "pid": pid.value, "title": title.value}


def force(hwnd: int) -> bool:
    """Put ``hwnd`` in front using the same technique the product uses."""
    if not hwnd or not u32.IsWindow(hwnd):
        return False
    current = int(u32.GetForegroundWindow() or 0)
    target_thread = u32.GetWindowThreadProcessId(hwnd, None)
    current_thread = u32.GetWindowThreadProcessId(current, None) if current else 0
    mine = k32.GetCurrentThreadId()
    attached = []
    for thread in {current_thread, target_thread}:
        if thread and thread != mine and u32.AttachThreadInput(mine, thread, True):
            attached.append(thread)
    try:
        u32.ShowWindow(hwnd, 9 if u32.IsIconic(hwnd) else 5)
        u32.BringWindowToTop(hwnd)
        u32.SetForegroundWindow(hwnd)
        u32.SetFocus(hwnd)
    finally:
        for thread in attached:
            u32.AttachThreadInput(mine, thread, False)
    return int(u32.GetForegroundWindow() or 0) == hwnd


def windows() -> list[tuple[int, int, str]]:
    found: list[tuple[int, int, str]] = []

    def callback(hwnd, _extra):
        if u32.IsWindowVisible(hwnd):
            title = ctypes.create_unicode_buffer(256)
            u32.GetWindowTextW(hwnd, title, 256)
            if title.value.strip():
                pid = ctypes.c_ulong()
                u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                found.append((int(hwnd), pid.value, title.value))
        return True

    u32.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)(callback), 0)
    return found


def find(pattern: str) -> tuple[int, int, str] | None:
    low = pattern.lower()
    for hwnd, pid, title in windows():
        if low in title.lower():
            return hwnd, pid, title
    return None


def chat(message: str, session: str, base: str = "http://127.0.0.1:8802") -> dict:
    body = {
        "message": message,
        "session": session,
        "new": True,
        "speak": False,
        "request_id": f"fg-{session}-{int(time.time() * 1000)}",
    }
    request = urllib.request.Request(
        f"{base}/api/chat",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    started = time.monotonic()
    payload = json.load(urllib.request.urlopen(request, timeout=300))
    payload["_ms"] = round((time.monotonic() - started) * 1000)
    return payload


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8802"
    anchor = find("Google Chrome") or find("Edge")
    if anchor is None:
        print("no anchor browser window found")
        return 2
    cases = [
        ("Open Notepad", "notepad"),
        ("Open Calculator", "calculator"),
        ("Open File Explorer", "explorer"),
    ]
    failures = 0
    for message, expect in cases:
        force(anchor[0])
        time.sleep(0.6)
        before = foreground()
        payload = chat(message, f"fg-{expect}", base)
        after = foreground()
        ok = expect in after["title"].lower() and after["hwnd"] != before["hwnd"]
        if not ok:
            failures += 1
        print(
            json.dumps(
                {
                    "command": message,
                    "before": before,
                    "after": after,
                    "ms": payload["_ms"],
                    "reply": str(payload.get("reply"))[:110],
                    "pass": ok,
                }
            )
        )
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
