from __future__ import annotations

import asyncio
import os
import subprocess
import time
from pathlib import Path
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


def _norm(text: str) -> str:
    return " ".join((text or "").lower().split())


def _result(ok: bool, message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": ok, "message": message, **extra}


def _windows_sync(limit: int = 40) -> list[dict[str, Any]]:
    auto = _uia()
    root = auto.GetRootControl()
    found: list[dict[str, Any]] = []
    for child in root.GetChildren():
        try:
            name = (child.Name or "").strip()
            if not name:
                continue
            found.append(
                {
                    "title": name[:120],
                    "type": child.ControlTypeName,
                    "handle": int(child.NativeWindowHandle or 0),
                    "pid": int(child.ProcessId or 0),
                }
            )
        except Exception:
            continue
        if len(found) >= limit:
            break
    return found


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


def _focus_sync(title: str, timeout: float) -> dict[str, Any]:
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"no window matching {title!r} within {timeout}s")
    hwnd = 0
    try:
        hwnd = int(getattr(window, "NativeWindowHandle", 0) or 0)
    except Exception:
        hwnd = 0
    try:
        window.SetActive()
        window.SetTopmost(False)
    except Exception as exc:
        return _result(False, f"focus failed: {type(exc).__name__}: {exc}")
    if hwnd:
        from adapters import browser as browser_adapter

        if not browser_adapter.focus_window(hwnd):
            front = browser_adapter.foreground()
            return _result(
                False,
                f"could not raise {(window.Name or '')[:60]} above "
                f"{(front.get('title') or 'the current window')[:60]}",
                title=(window.Name or "")[:120],
                foreground_title=front.get("title"),
            )
    return _result(True, f"focused {(window.Name or '')[:80]}", title=(window.Name or "")[:120])


def _walk(control: Any, depth: int, limit: int, out: list[dict[str, Any]]) -> None:
    if depth <= 0 or len(out) >= limit:
        return
    try:
        children = control.GetChildren()
    except Exception:
        return
    for child in children:
        if len(out) >= limit:
            return
        try:
            name = (child.Name or "").strip()
            kind = child.ControlTypeName
        except Exception:
            continue
        if name:
            out.append({"name": name[:80], "type": kind, "depth": depth})
        _walk(child, depth - 1, limit, out)


def _inspect_sync(title: str, depth: int, limit: int, timeout: float) -> dict[str, Any]:
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"no window matching {title!r}")
    out: list[dict[str, Any]] = []
    _walk(window, max(1, min(depth, 6)), max(1, min(limit, 200)), out)
    return _result(True, f"{len(out)} controls", controls=out)


def _find_control_sync(window: Any, name: str, kind: str | None, timeout: float) -> Any:
    auto = _uia()
    needle = _norm(name)
    deadline = time.monotonic() + timeout
    while True:
        stack = [window]
        while stack:
            current = stack.pop()
            try:
                children = current.GetChildren()
            except Exception:
                children = []
            for child in children:
                try:
                    label = _norm(child.Name or "")
                    ctype = child.ControlTypeName
                except Exception:
                    continue
                if needle and needle in label and (kind is None or kind.lower() in ctype.lower()):
                    return child
                stack.append(child)
        if time.monotonic() >= deadline:
            return None
        time.sleep(POLL)


def _click_sync(title: str, name: str, kind: str | None, timeout: float) -> dict[str, Any]:
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"no window matching {title!r}")
    control = _find_control_sync(window, name, kind, timeout)
    if control is None:
        return _result(False, f"no control matching {name!r} in {title!r}")
    try:
        control.Click(simulateMove=False)
        return _result(True, f"clicked {name!r}")
    except Exception as exc:
        return _result(False, f"click failed: {type(exc).__name__}: {exc}")


def _type_sync(title: str, name: str | None, text: str, timeout: float) -> dict[str, Any]:
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"no window matching {title!r}")
    try:
        window.SetActive()
    except Exception:
        pass
    if name:
        control = _find_control_sync(window, name, None, timeout)
        if control is None:
            return _result(False, f"no control matching {name!r}")
        try:
            control.SetFocus()
            control.SendKeys(text, waitTime=0.01)
            return _result(True, f"typed into {name!r}")
        except Exception as exc:
            return _result(False, f"type failed: {type(exc).__name__}: {exc}")
    try:
        auto = _uia()
        auto.SendKeys(text, waitTime=0.01)
        return _result(True, "typed into focused window")
    except Exception as exc:
        return _result(False, f"type failed: {type(exc).__name__}: {exc}")


def _keys_sync(title: str, keys: str, timeout: float) -> dict[str, Any]:
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"no window matching {title!r}")
    try:
        window.SetActive()
        auto = _uia()
        auto.SendKeys(keys, waitTime=0.02)
        return _result(True, f"sent {keys}")
    except Exception as exc:
        return _result(False, f"keys failed: {type(exc).__name__}: {exc}")


def _read_sync(title: str, limit: int, timeout: float) -> dict[str, Any]:
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"no window matching {title!r}")
    texts: list[str] = []
    stack = [window]
    while stack and len(texts) < limit:
        current = stack.pop()
        try:
            children = current.GetChildren()
        except Exception:
            children = []
        for child in children:
            try:
                name = (child.Name or "").strip()
                kind = child.ControlTypeName
            except Exception:
                continue
            if name and kind in {"TextControl", "EditControl", "DocumentControl", "ListItemControl"}:
                texts.append(name[:200])
            stack.append(child)
    return _result(True, f"{len(texts)} text nodes", text=texts[:limit])


def _wait_sync(title: str, name: str | None, timeout: float) -> dict[str, Any]:
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"window {title!r} did not appear within {timeout}s")
    if not name:
        return _result(True, f"window {title!r} is present")
    control = _find_control_sync(window, name, None, timeout)
    if control is None:
        return _result(False, f"control {name!r} did not appear within {timeout}s")
    return _result(True, f"control {name!r} is present")


def _scroll_sync(
    title: str, direction: str, steps: int, delay: float, timeout: float
) -> dict[str, Any]:
    """Scroll a window in small increments with a pause between each."""
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"no window matching {title!r}")
    code = 0x22 if direction == "down" else 0x21
    try:
        window.SetActive()
        auto = _uia()
        for _ in range(max(1, steps)):
            auto.SendKey(code)
            time.sleep(max(0.0, delay))
        return _result(
            True,
            f"scrolled {direction} {steps} step(s)",
            direction=direction,
            steps=steps,
            delay=delay,
        )
    except Exception as exc:
        return _result(False, f"scroll failed: {type(exc).__name__}: {exc}")


async def _run(fn: Any, *args: Any) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(fn, *args)
    except Exception as exc:
        return _result(False, f"{type(exc).__name__}: {exc}")


async def windows(limit: int = 40) -> dict[str, Any]:
    found = await _run(_windows_sync, limit)
    if isinstance(found, list):
        return _result(True, f"{len(found)} windows", windows=found)
    return found


async def focus(title: str, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_focus_sync, title, timeout)


async def inspect(title: str, depth: int = 3, limit: int = 60, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_inspect_sync, title, depth, limit, timeout)


async def click(title: str, name: str, kind: str | None = None, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_click_sync, title, name, kind, timeout)


async def type_text(title: str, text: str, name: str | None = None, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_type_sync, title, name, text, timeout)


async def keys(title: str, keys: str, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_keys_sync, title, keys, timeout)


async def read(title: str, limit: int = 40, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_read_sync, title, limit, timeout)


async def wait_for(title: str, name: str | None = None, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_wait_sync, title, name, timeout)


async def scroll(
    title: str,
    direction: str = "down",
    steps: int = 3,
    delay: float = 0.6,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    return await _run(_scroll_sync, title, direction, steps, delay, timeout)


def _navigate_sync(title: str, url: str, timeout: float) -> dict[str, Any]:
    """Point an existing window at ``url`` through its address bar."""
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"no window matching {title!r}")
    try:
        window.SetActive()
        auto = _uia()
        auto.SendKeys("{Ctrl}l", waitTime=0.05)
        time.sleep(0.25)
        auto.SendKeys(url, waitTime=0.02)
        time.sleep(0.15)
        auto.SendKey(0x0D)
        time.sleep(0.4)
    except Exception as exc:
        return _result(False, f"{type(exc).__name__}: {exc}")
    return _result(True, f"navigated to {url}", url=url)


async def navigate(title: str, url: str, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_navigate_sync, title, url, timeout)


KNOWN_FOLDERS = {
    "downloads": "Downloads",
    "documents": "Documents",
    "desktop": "Desktop",
    "pictures": "Pictures",
    "music": "Music",
    "videos": "Videos",
}


def _folder_path(name: str) -> Path | None:
    key = _norm(name)
    if key in KNOWN_FOLDERS:
        candidate = Path.home() / KNOWN_FOLDERS[key]
        if candidate.is_dir():
            return candidate
        onedrive = Path(os.environ.get("OneDrive", "")) / KNOWN_FOLDERS[key]
        if onedrive.is_dir():
            return onedrive
        return None
    candidate = Path(os.path.expandvars(os.path.expanduser(name)))
    return candidate if candidate.is_dir() else None


def _explorer_sync(target: str) -> dict[str, Any]:
    path = _folder_path(target)
    if path is None:
        return _result(False, f"folder not found: {target}")
    try:
        subprocess.Popen(["explorer.exe", str(path)])
    except OSError as exc:
        return _result(False, f"explorer failed: {exc}")
    return _result(True, f"opened {path}", path=str(path))


async def explorer_open(target: str) -> dict[str, Any]:
    return await _run(_explorer_sync, target)


def _windows_version_sync() -> dict[str, Any]:
    import platform

    return _result(
        True,
        f"{platform.system()} {platform.release()} {platform.version()}",
        system=platform.system(),
        release=platform.release(),
        version=platform.version(),
        build=platform.win32_ver()[1] if hasattr(platform, "win32_ver") else "",
        machine=platform.machine(),
    )


async def windows_version() -> dict[str, Any]:
    return await _run(_windows_version_sync)
