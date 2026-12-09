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


def _window_state_sync(title: str, action: str, timeout: float) -> dict[str, Any]:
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


def _mouse_sync(
    action: str,
    x: int | None,
    y: int | None,
    amount: int,
    to_x: int | None,
    to_y: int | None,
    duration: float,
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
) -> dict[str, Any]:
    return await _run(_mouse_sync, action, x, y, amount, to_x, to_y, duration)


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
