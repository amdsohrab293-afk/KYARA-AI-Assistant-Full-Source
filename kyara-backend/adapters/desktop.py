from __future__ import annotations

import asyncio
import subprocess
import time
from typing import Any

DEFAULT_TIMEOUT = 8.0
POLL = 0.25


def _uia() -> Any:
    try:
        import ctypes

        u32 = ctypes.windll.user32
        h_input = u32.OpenInputDesktop(0, False, 0x01FF)
        if h_input:
            u32.SetThreadDesktop(h_input)
    except Exception:
        pass
    import uiautomation as auto

    return auto


def _result(ok: bool, message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": ok, "message": message, **extra}


def _norm(text: str) -> str:
    return " ".join((text or "").lower().split())


def _find_window_sync(title: str, timeout: float) -> Any:
    auto = _uia()
    needle = _norm(title)
    tokens = [t for t in needle.split() if len(t) > 3]
    deadline = time.monotonic() + timeout
    while True:
        root = auto.GetRootControl()
        fallback = None
        for child in root.GetChildren():
            try:
                name = _norm(child.Name or "")
            except Exception:
                continue
            if not name:
                continue
            if needle and needle in name:
                return child
            if fallback is None and tokens and any(t in name for t in tokens):
                fallback = child
        if fallback is not None:
            return fallback
        if time.monotonic() >= deadline:
            return None
        time.sleep(POLL)


def _active_sync() -> dict[str, Any]:
    auto = _uia()
    try:
        control = auto.GetForegroundControl()
    except Exception as exc:
        return _result(False, f"could not read the foreground window: {type(exc).__name__}: {exc}")
    if control is None:
        return _result(False, "no foreground window")
    try:
        window = control.GetTopLevelControl()
        name = (window.Name or "").strip()
        pid = int(window.ProcessId or 0)
    except Exception as exc:
        return _result(False, f"could not read the foreground window: {type(exc).__name__}: {exc}")
    return _result(
        True,
        f"active window is {name[:80] or 'unnamed'}",
        title=name[:120],
        pid=pid,
        process=_process_name(pid),
    )


def _process_name(pid: int) -> str:
    if not pid:
        return ""
    try:
        import psutil

        return psutil.Process(pid).name()
    except Exception:
        pass
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=2,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    if not out or out.startswith("INFO:"):
        return ""
    first = out.splitlines()[0]
    parts = [p.strip('"') for p in first.split('","')]
    return parts[0] if parts else ""


_WIN32_STATE_ACTIONS = {"minimize": 6, "maximize": 3, "restore": 9}


def _win32_find_hwnd(title_fragment: str, timeout: float) -> int | None:
    """Find a visible top-level window whose title contains ``title_fragment``."""
    import ctypes

    wanted = (title_fragment or "").strip().lower()
    if not wanted:
        return None
    u32 = ctypes.windll.user32
    found: list[int] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def _cb(hwnd, _l):
        if not u32.IsWindowVisible(hwnd):
            return True
        buf = ctypes.create_unicode_buffer(512)
        u32.GetWindowTextW(hwnd, buf, 512)
        if wanted in buf.value.lower():
            found.append(hwnd)
            return False
        return True

    u32.EnumWindows(_cb, None)
    return found[0] if found else None


def _window_state_sync(title: str, action: str, timeout: float) -> dict[str, Any]:
    import ctypes

    u32 = ctypes.windll.user32
    # Pure win32 first: UIA window patterns (Minimize/Restore/Close) can hang
    # indefinitely in-process; ShowWindow/WM_CLOSE are reliable and verifiable.
    hwnd = _win32_find_hwnd(title, timeout)
    if hwnd is not None:
        buf = ctypes.create_unicode_buffer(512)
        u32.GetWindowTextW(hwnd, buf, 512)
        name = buf.value[:80] or title[:80]
        if action in _WIN32_STATE_ACTIONS:
            before_iconic, before_zoomed = bool(u32.IsIconic(hwnd)), bool(u32.IsZoomed(hwnd))
            u32.ShowWindow(hwnd, _WIN32_STATE_ACTIONS[action])
            time.sleep(0.35)
            after_iconic, after_zoomed = bool(u32.IsIconic(hwnd)), bool(u32.IsZoomed(hwnd))
            ok = {
                "minimize": after_iconic and not before_iconic,
                "maximize": after_zoomed and not before_zoomed,
                "restore": not after_iconic and (before_iconic or before_zoomed or not after_zoomed) and u32.IsWindowVisible(hwnd),
            }.get(action, False)
            if ok and action == "restore":
                from adapters.browser import focus_window

                focus_window(hwnd, 1.0)
            if ok:
                return _result(True, f"{action}d {name}", title=name, action=action)
            return _result(False, f"{action} had no visible effect on {name}", title=name, action=action)
        if action == "close":
            u32.SendMessageTimeoutW(hwnd, 0x0010, 0, 0, 0x0002, 3000, None)
            time.sleep(0.5)
            if not u32.IsWindow(hwnd):
                return _result(True, f"closed {name}", title=name, action=action)
            return _result(False, f"{name} is still open after WM_CLOSE", title=name, action=action)
        # fall through to UIA for unknown actions
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"no window matching {title!r} within {timeout}s")
    name = (window.Name or "")[:80]
    try:
        if action == "minimize":
            window.Minimize()
        elif action == "maximize":
            window.Maximize()
        elif action == "restore":
            window.Restore()
        elif action == "close":
            window.GetWindowPattern().Close()
        else:
            return _result(False, f"unknown window action {action!r}")
    except Exception as exc:
        return _result(False, f"{action} failed: {type(exc).__name__}: {exc}", title=name)
    time.sleep(0.4)
    return _result(True, f"{action}d {name}", title=name, action=action)


def _running_sync(name: str) -> dict[str, Any]:
    wanted = _norm(name)
    if not wanted:
        return _result(False, "an application name is required")
    try:
        out = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        return _result(False, f"tasklist failed: {type(exc).__name__}: {exc}")
    matches: list[dict[str, Any]] = []
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) < 2:
            continue
        image = parts[0]
        stem = image[:-4] if image.lower().endswith(".exe") else image
        if wanted in _norm(stem) or _norm(stem) in wanted:
            try:
                pid = int(parts[1])
            except ValueError:
                pid = 0
            matches.append({"image": image, "pid": pid})
    if not matches:
        return _result(False, f"{name} is not running", running=False, matches=[])
    return _result(
        True,
        f"{name} is running ({len(matches)} process{'es' if len(matches) > 1 else ''})",
        running=True,
        matches=matches[:8],
    )


def _guard_target(
    title: str,
    x: int | None,
    y: int | None,
    expect_hwnd: int | None,
    expect_rect: dict[str, Any] | None,
    tolerance: int,
) -> dict[str, Any] | None:
    """Refuse a coordinate action when the target window moved or changed.

    Returns None when the target is still valid, otherwise a failure result.
    The window is re-resolved immediately before the click, so a stale
    coordinate captured from an earlier locate cannot land on whatever now
    occupies that point.
    """
    import uia as uia_module

    window = uia_module._find_window_sync(title, 0.5)
    if window is None:
        return _result(False, f"target window {title!r} is gone; click not sent", status="stale")
    try:
        hwnd = int(window.NativeWindowHandle or 0)
    except Exception:
        hwnd = 0
    if expect_hwnd and hwnd and hwnd != int(expect_hwnd):
        return _result(
            False,
            f"target window identity changed (hwnd {expect_hwnd} -> {hwnd}); click not sent",
            status="stale",
            hwnd=hwnd,
        )
    rect = uia_module._rect_of(window)
    if rect is None:
        return _result(False, f"target window {title!r} has no usable geometry; click not sent", status="stale")
    if expect_rect:
        drift = max(
            abs(int(rect["left"]) - int(expect_rect.get("left", rect["left"]))),
            abs(int(rect["top"]) - int(expect_rect.get("top", rect["top"]))),
            abs(int(rect["width"]) - int(expect_rect.get("width", rect["width"]))),
            abs(int(rect["height"]) - int(expect_rect.get("height", rect["height"]))),
        )
        if drift > max(0, int(tolerance)):
            return _result(
                False,
                f"target window moved or resized by {drift}px (tolerance {tolerance}); click not sent",
                status="stale",
                drift=drift,
                rect=rect,
            )
    if x is not None and y is not None:
        if not (
            rect["left"] <= int(x) <= rect["right"] and rect["top"] <= int(y) <= rect["bottom"]
        ):
            return _result(
                False,
                f"point {int(x)},{int(y)} is outside {title!r} at {rect['left']},{rect['top']}"
                f" {rect['width']}x{rect['height']}; click not sent",
                status="outside",
                rect=rect,
            )
    return None


def _mouse_sync(
    action: str,
    x: int | None,
    y: int | None,
    amount: int,
    to_x: int | None,
    to_y: int | None,
    duration: float,
    window: str = "",
    expect_hwnd: int | None = None,
    expect_rect: dict[str, Any] | None = None,
    tolerance: int = 8,
) -> dict[str, Any]:
    auto = _uia()

    def _pos() -> tuple[int, int]:
        raw = auto.GetCursorPos()
        if isinstance(raw, (tuple, list)) and len(raw) >= 2:
            return int(raw[0]), int(raw[1])
        return int(getattr(raw, "x", 0)), int(getattr(raw, "y", 0))

    aliases = {
        "double": "double_click",
        "doubleclick": "double_click",
        "right": "right_click",
        "rightclick": "right_click",
        "left": "click",
    }
    action = aliases.get(str(action or "").lower(), str(action or "").lower())
    try:
        if action == "move":
            if x is None or y is None:
                return _result(False, "move needs x and y")
            auto.SetCursorPos(int(x), int(y))
            px, py = _pos()
            return _result(True, f"moved cursor to {px},{py}", x=px, y=py)
        if action in ("click", "double_click", "right_click"):
            if window:
                blocked = _guard_target(window, x, y, expect_hwnd, expect_rect, tolerance)
                if blocked is not None:
                    return blocked
            if x is not None and y is not None:
                auto.SetCursorPos(int(x), int(y))
            px, py = _pos()
            if action == "click":
                auto.Click(px, py)
            elif action == "double_click":
                auto.Click(px, py)
                time.sleep(min(0.08, max(0.02, auto.GetDoubleClickTime() / 4000.0)))
                auto.Click(px, py)
            else:
                auto.RightClick(px, py)
            return _result(True, f"{action} at {px},{py}", x=px, y=py)
        if action == "scroll":
            if x is not None and y is not None:
                auto.SetCursorPos(int(x), int(y))
            step = int(amount or 3)
            auto.WheelDown(step) if step >= 0 else auto.WheelUp(abs(step))
            return _result(True, f"scrolled {'down' if step >= 0 else 'up'} {abs(step)} step(s)")
        if action == "drag":
            if x is None or y is None or to_x is None or to_y is None:
                return _result(False, "drag needs x, y, to_x and to_y")
            if window:
                blocked = _guard_target(window, x, y, expect_hwnd, expect_rect, tolerance)
                if blocked is not None:
                    return blocked
            auto.SetCursorPos(int(x), int(y))
            auto.MoveTo(int(x), int(y))
            auto.DragDrop(int(x), int(y), int(to_x), int(to_y))
            px, py = _pos()
            return _result(True, f"dragged to {px},{py}", x=px, y=py)
    except Exception as exc:
        return _result(False, f"{action} failed: {type(exc).__name__}: {exc}")
    return _result(False, f"unknown mouse action {action!r}")


def _explorer_sync(action: str, target: str, timeout: float) -> dict[str, Any]:
    auto = _uia()
    window = _find_window_sync("File Explorer", timeout)
    if window is None:
        window = _find_window_sync("Explorer", 1.0)
    if window is None:
        return _result(False, "no File Explorer window is open")
    try:
        window.SetActive()
    except Exception:
        pass
    if action in ("back", "forward", "up"):
        keys = {"back": "{ALT}{LEFT}", "forward": "{ALT}{RIGHT}", "up": "{ALT}{UP}"}[action]
        try:
            window.SendKeys(keys)
        except Exception as exc:
            return _result(False, f"{action} failed: {type(exc).__name__}: {exc}")
        time.sleep(0.8)
        return _result(True, f"explorer {action}")
    if action == "open":
        if not target:
            return _result(False, "open needs a path")
        try:
            window.SendKeys("{CTRL}l")
            time.sleep(0.2)
            window.SendKeys(target, waitTime=0.05)
            window.SendKeys("{ENTER}")
        except Exception as exc:
            return _result(False, f"open failed: {type(exc).__name__}: {exc}")
        time.sleep(1.0)
        return _result(True, f"explorer opened {target}", target=target)
    if action == "select":
        if not target:
            return _result(False, "select needs a name")
        try:
            window.SendKeys("{CTRL}l")
            time.sleep(0.2)
            window.SendKeys(target, waitTime=0.05)
            window.SendKeys("{ENTER}")
        except Exception as exc:
            return _result(False, f"select failed: {type(exc).__name__}: {exc}")
        time.sleep(0.8)
        return _result(True, f"explorer selected {target}", target=target)
    return _result(False, f"unknown explorer action {action!r}")


async def _run(fn: Any, *args: Any) -> dict[str, Any]:
    return await asyncio.to_thread(fn, *args)


async def active_window() -> dict[str, Any]:
    return await _run(_active_sync)


async def window_state(title: str, action: str, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_window_state_sync, title, action, timeout)


async def running(name: str) -> dict[str, Any]:
    return await _run(_running_sync, name)


async def mouse(
    action: str,
    x: int | None = None,
    y: int | None = None,
    amount: int = 3,
    to_x: int | None = None,
    to_y: int | None = None,
    duration: float = 0.2,
    window: str = "",
    expect_hwnd: int | None = None,
    expect_rect: dict[str, Any] | None = None,
    tolerance: int = 8,
) -> dict[str, Any]:
    return await _run(
        _mouse_sync,
        action,
        x,
        y,
        amount,
        to_x,
        to_y,
        duration,
        window,
        expect_hwnd,
        expect_rect,
        tolerance,
    )


async def explorer(action: str, target: str = "", timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_explorer_sync, action, target, timeout)


async def switch_to(name: str, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """Focus a running app by process name, falling back to a window-title match."""
    probe = await running(name)
    if not probe.get("ok"):
        return _result(False, f"{name} is not running", running=False)
    import uia as uia_module

    focused = await uia_module.focus(name, timeout)
    if focused.get("ok"):
        return {**focused, "running": True}
    return _result(False, f"{name} is running but no window matched", running=True)
