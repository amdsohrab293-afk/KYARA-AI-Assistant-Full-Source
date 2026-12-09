from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import winreg
from pathlib import Path
from typing import Any

from .util import fail, ok, require_force, require_windows

START_MENU_DIRS = (
    Path("C:/ProgramData/Microsoft/Windows/Start Menu/Programs"),
    Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
)
APP_PATH_KEYS = (
    (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\App Paths"),
    (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\App Paths"),
)
CACHE: dict[str, dict[str, Any]] = {}


def _shortcuts() -> dict[str, Path]:
    found: dict[str, Path] = {}
    for root in START_MENU_DIRS:
        if not root.is_dir():
            continue
        for path in root.rglob("*.lnk"):
            key = path.stem.lower()
            found.setdefault(key, path)
    return found


def _app_paths() -> dict[str, str]:
    found: dict[str, str] = {}
    for hive, subkey in APP_PATH_KEYS:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                count = winreg.QueryInfoKey(key)[0]
                for index in range(count):
                    name = winreg.EnumKey(key, index)
                    try:
                        with winreg.OpenKey(key, name) as entry:
                            target, _ = winreg.QueryValueEx(entry, "")
                    except OSError:
                        continue
                    if isinstance(target, str) and target:
                        found.setdefault(name.lower(), target)
        except OSError:
            continue
    return found


def _packaged() -> dict[str, dict[str, Any]]:
    """AppX/MSIX apps from Get-StartApps. An AppID containing "!" is packaged."""
    found: dict[str, dict[str, Any]] = {}
    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Get-StartApps | ConvertTo-Json -Compress",
            ],
            capture_output=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return found
    text = proc.stdout.decode("utf-8", "replace").strip()
    if not text:
        return found
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return found
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return found
    for item in data:
        if not isinstance(item, dict):
            continue
        app_id = str(item.get("AppID") or "").strip()
        label = str(item.get("Name") or "").strip()
        if not app_id or "!" not in app_id or not label:
            continue
        found.setdefault(label.lower(), {"kind": "packaged", "target": app_id})
    return found


def build_cache() -> dict[str, dict[str, Any]]:
    if CACHE:
        return CACHE
    for name, path in _shortcuts().items():
        CACHE[name] = {"kind": "shortcut", "target": str(path)}
    for name, target in _app_paths().items():
        CACHE.setdefault(name, {"kind": "apppath", "target": target})
    for name, entry in _packaged().items():
        CACHE.setdefault(name, entry)
    return CACHE


def resolve(name: str) -> dict[str, Any] | None:
    """Shortcut, then App Paths, then packaged, then PATH, then a unique prefix."""
    key = name.strip().lower()
    if not key:
        return None
    cache = build_cache()
    if key in cache:
        return dict(cache[key])
    if f"{key}.exe" in cache:
        return dict(cache[f"{key}.exe"])
    if key.endswith(".exe") and Path(key).is_file():
        return {"kind": "path", "target": str(Path(name).resolve())}
    found = shutil.which(name)
    if found:
        return {"kind": "path", "target": found}
    if not key.endswith(".exe"):
        found = shutil.which(f"{name}.exe")
        if found:
            return {"kind": "path", "target": found}
    matches = [(cached, entry) for cached, entry in cache.items() if cached.startswith(key)]
    if len(matches) == 1:
        return dict(matches[0][1])
    return None


def _lnk_target(path: str) -> str:
    """Resolve a .lnk to its target file. Empty on failure."""
    try:
        import win32com.client

        shell = win32com.client.Dispatch("WScript.Shell")
        target = shell.CreateShortCut(path).Targetpath
        return str(target) if target else ""
    except Exception:
        return ""


def launch(entry: dict[str, Any]) -> dict[str, Any]:
    """Start a resolved entry. Packaged apps launch through the AppsFolder shell."""
    kind = entry.get("kind")
    target = entry.get("target")
    if not target:
        return fail("entry has no target")
    try:
        if kind == "packaged":
            subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{target}"], close_fds=True)
        elif str(target).lower().endswith(".lnk") and (on_path := shutil.which(Path(str(target)).stem + ".exe")):
            subprocess.Popen([on_path], close_fds=True)
        else:
            try:
                os.startfile(target)
            except OSError:
                if str(target).lower().endswith(".lnk"):
                    resolved = _lnk_target(str(target))
                    if resolved and Path(resolved).is_file():
                        os.startfile(resolved)
                    else:
                        on_path = shutil.which(Path(str(target)).stem + ".exe")
                        if on_path:
                            os.startfile(on_path)
                        else:
                            raise
                elif Path(str(target)).is_file():
                    subprocess.Popen([str(target)], close_fds=True)
                else:
                    raise
    except OSError as exc:
        return fail(f"failed to launch {target!r}: {exc}")
    return ok(f"launched {target}", kind=kind, target=target)


def _processes(name: str) -> list[Any]:
    import psutil

    wanted = name.strip().lower()
    if wanted.endswith(".exe"):
        wanted = wanted[:-4]
    matches = []
    for proc in psutil.process_iter(["pid", "name"]):
        proc_name = (proc.info.get("name") or "").lower()
        if proc_name.endswith(".exe"):
            proc_name = proc_name[:-4]
        if proc_name == wanted or (
            proc_name.startswith(wanted)
            and len(proc_name) > len(wanted)
            and proc_name[len(wanted)] in ".-_"
        ):
            matches.append(proc)
    return matches


_SHELL_TITLES = {"program manager", "shell_traywnd", "workerw", "progman"}


def _is_shell_window(title: str) -> bool:
    """Desktop and taskbar windows are visible but activating them does nothing."""
    low = (title or "").strip().lower()
    return not low or low in _SHELL_TITLES


def _windows_for_pids(pids: set[int]) -> list[tuple[int, str]]:
    try:
        import ctypes

        u32 = ctypes.windll.user32
        h_input = u32.OpenInputDesktop(0, False, 0x01FF)
        if h_input:
            u32.SetThreadDesktop(h_input)
    except Exception:
        pass
    import win32gui
    import win32process

    found: list[tuple[int, str]] = []

    def callback(hwnd: int, _extra: Any) -> bool:
        if win32gui.IsWindowVisible(hwnd):
            title = win32gui.GetWindowText(hwnd)
            if (
                title
                and not _is_shell_window(title)
                and win32process.GetWindowThreadProcessId(hwnd)[1] in pids
            ):
                found.append((hwnd, title))
        return True

    win32gui.EnumWindows(callback, None)
    return found


def _windows_by_title(pattern: str) -> list[tuple[int, str]]:
    """Find real windows whose title contains ``pattern``, across all processes.

    Needed for hosted windows (Calculator's frame belongs to
    ApplicationFrameHost.exe) and for apps that reuse an existing window.
    """
    wanted = (pattern or "").strip().lower()
    if not wanted:
        return []
    import win32gui

    found: list[tuple[int, str]] = []

    def callback(hwnd: int, _extra: Any) -> bool:
        if win32gui.IsWindowVisible(hwnd):
            title = win32gui.GetWindowText(hwnd)
            if title and not _is_shell_window(title) and wanted in title.lower():
                found.append((hwnd, title))
        return True

    win32gui.EnumWindows(callback, None)
    return found


def _target_window(pids: set[int], name: str) -> tuple[int, str] | None:
    """Pick the window to raise: the process's own window, else a title match."""
    windows = _windows_for_pids(pids)
    if windows:
        return windows[0]
    for pattern in (name, name.replace("calc", "calculator")):
        matches = _windows_by_title(pattern)
        if matches:
            return matches[0]
    return None


def _activate_verified(hwnd: int, settle: float = 0.9) -> bool:
    """Activate, then re-check after a settle delay to catch focus thieves.

    KYARA's own console or the launching shell can steal focus a moment after
    a successful activation, so the activation moment alone is not proof. One
    safe re-activation follows a detected steal; the final state decides.
    """
    if not _activate_window(hwnd):
        return False
    try:
        import ctypes
        import time

        time.sleep(settle)
        u32 = ctypes.windll.user32
        if int(u32.GetForegroundWindow() or 0) == hwnd:
            return True
        if not _activate_window(hwnd, 1.0):
            return False
        time.sleep(0.4)
        return int(u32.GetForegroundWindow() or 0) == hwnd
    except Exception:
        return False


def _activate_window(hwnd: int, timeout: float = 1.5) -> bool:
    """Raise ``hwnd`` and confirm it is genuinely foreground, not merely visible."""
    try:
        import ctypes
        import time

        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        if not hwnd or not u32.IsWindow(hwnd):
            return False
        hdesk = u32.OpenDesktopW("Default", 0, False, 0x01FF)
        if not hdesk:
            hdesk = u32.OpenInputDesktop(0, False, 0x01FF)
        if hdesk:
            u32.SetThreadDesktop(hdesk)
        deadline = time.monotonic() + max(0.2, timeout)
        attempt = 0
        while time.monotonic() < deadline:
            attempt += 1
            u32.ShowWindow(hwnd, 9 if u32.IsIconic(hwnd) else 5)
            current = int(u32.GetForegroundWindow() or 0)
            if current == hwnd:
                return True
            target_thread = u32.GetWindowThreadProcessId(hwnd, None)
            current_thread = u32.GetWindowThreadProcessId(current, None) if current else 0
            mine = k32.GetCurrentThreadId()
            attached = []
            for thread in {current_thread, target_thread}:
                if thread and thread != mine and u32.AttachThreadInput(mine, thread, True):
                    attached.append(thread)
            try:
                u32.BringWindowToTop(hwnd)
                u32.SetForegroundWindow(hwnd)
                u32.SetFocus(hwnd)
            finally:
                for thread in attached:
                    u32.AttachThreadInput(mine, thread, False)
            if int(u32.GetForegroundWindow() or 0) == hwnd:
                return True
            u32.keybd_event(0x12, 0, 0, 0)
            u32.keybd_event(0x12, 0, 2, 0)
            time.sleep(0.12 if attempt < 4 else 0.25)
        return int(u32.GetForegroundWindow() or 0) == hwnd
    except Exception:
        return False


def open_app(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    if not args:
        return fail("usage: app open NAME")
    name = " ".join(args)
    if ctx.get("dry_run"):
        return ok(f"dry-run: would open {name}", app=name, dry_run=True)
    running = _processes(name)
    if running:
        target_window = _target_window({proc.pid for proc in running}, name)
        if target_window:
            activated = _activate_verified(target_window[0])
            return ok(
                (
                    f"{name} already running, activated {target_window[1]!r}"
                    if activated
                    else f"{name} already running, but could not raise {target_window[1]!r} to the foreground"
                ),
                app=name,
                pid=running[0].pid,
                activated=activated,
                verified=activated,
                window=target_window[1],
                hwnd=target_window[0],
            )
        entry_running = resolve(name)
        if entry_running:
            # Clear windowless zombie processes (e.g. Win11 UWP Notepad) that block new instances
            for proc in running:
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except Exception:
                    pass
            time.sleep(0.3)
            launch(entry_running)
            retry_deadline = time.time() + 6
            while time.time() < retry_deadline:
                target_window = _target_window({proc.pid for proc in _processes(name)}, name)
                if target_window:
                    activated = _activate_verified(target_window[0])
                    return ok(
                        (
                            f"opened a new {name} window and brought {target_window[1]!r} to the foreground"
                            if activated
                            else f"opened a new {name} window but could not raise {target_window[1]!r} to the foreground"
                        ),
                        app=name,
                        pid=running[0].pid,
                        verified=activated,
                        activated=activated,
                        window=target_window[1],
                        hwnd=target_window[0],
                    )
                time.sleep(0.25)
        return ok(
            f"{name} already running (pid {running[0].pid}) but no window could be identified",
            app=name,
            pid=running[0].pid,
            verified=False,
            activated=False,
        )
    entry = resolve(name)
    if not entry:
        return fail(f"could not resolve app {name!r} (process, PATH, Start Menu, App Paths)")
    target = entry["target"]
    launched = launch(entry)
    if not launched.get("ok"):
        return fail(f"failed to launch {name!r} from {target}: {launched.get('message', 'launch failed')}")
    deadline = time.time() + 10
    launched_pid = None
    while time.time() < deadline:
        running = _processes(name)
        if running:
            target_window = _target_window({proc.pid for proc in running}, name)
            if target_window:
                activated = _activate_verified(target_window[0])
                return ok(
                    (
                        f"opened {name} (pid {running[0].pid}) and brought window {target_window[1]!r} to the foreground"
                        if activated
                        else f"opened {name} (pid {running[0].pid}) but could not raise window {target_window[1]!r} to the foreground"
                    ),
                    app=name,
                    pid=running[0].pid,
                    source=entry["kind"],
                    target=target,
                    verified=activated,
                    activated=activated,
                    window=target_window[1],
                    hwnd=target_window[0],
                )
            launched_pid = running[0].pid
            time.sleep(0.25)
    if launched_pid is not None:
        return ok(
            f"opened {name} (pid {launched_pid}) via {entry['kind']} but no window could be identified",
            app=name,
            pid=launched_pid,
            source=entry["kind"],
            target=target,
            verified=False,
            activated=False,
        )
        time.sleep(0.25)
    return fail(f"launched {name} via {entry['kind']} but process did not start within 10s")


def quit_app(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    if not args:
        return fail("usage: app quit NAME [--force]")
    name = " ".join(args)
    force = bool(ctx.get("force"))
    if ctx.get("dry_run"):
        return ok(f"dry-run: would quit {name}", app=name, dry_run=True, force=force)
    running = _processes(name)
    if not running:
        return fail(f"{name} is not running")
    import win32con
    import win32gui

    pids = {proc.pid for proc in running}
    windows = _windows_for_pids(pids)
    window_deadline = time.time() + 5
    while not windows and time.time() < window_deadline:
        time.sleep(0.25)
        windows = _windows_for_pids(pids)
    for hwnd, _title in windows:
        try:
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        except Exception:
            continue
    deadline = time.time() + 8
    while time.time() < deadline:
        if not any(proc.is_running() for proc in running):
            return ok(f"quit {name} gracefully", app=name, forced=False, pids=sorted(pids))
        time.sleep(0.25)
    if not force:
        return fail(
            f"{name} did not close within 8s; rerun with --force to terminate it",
            app=name,
            pids=sorted(pids),
        )
    for proc in running:
        try:
            proc.terminate()
        except Exception:
            continue
    deadline = time.time() + 5
    while time.time() < deadline:
        if not any(proc.is_running() for proc in running):
            return ok(f"force-terminated {name}", app=name, forced=True, pids=sorted(pids))
        time.sleep(0.25)
    for proc in running:
        try:
            proc.kill()
        except Exception:
            continue
    return ok(f"force-killed {name}", app=name, forced=True, pids=sorted(pids))


def activate_app(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    if not args:
        return fail("usage: app activate NAME")
    name = " ".join(args)
    if ctx.get("dry_run"):
        return ok(f"dry-run: would activate {name}", app=name, dry_run=True)
    running = _processes(name)
    if not running:
        return fail(f"{name} is not running")
    windows = _windows_for_pids({proc.pid for proc in running})
    if not windows:
        return fail(f"{name} is running but has no visible window")
    _activate_window(windows[0][0])
    return ok(f"activated {windows[0][1]!r}", app=name, title=windows[0][1], hwnd=windows[0][0])


def front(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    import psutil
    import win32gui
    import win32process

    hwnd = win32gui.GetForegroundWindow()
    title = win32gui.GetWindowText(hwnd)
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    try:
        process = psutil.Process(pid).name()
    except Exception:
        process = "unknown"
    return ok(f"front window {title!r} ({process}, pid {pid})", title=title, process=process, pid=pid)


def running(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    if not args:
        return fail("usage: app running NAME")
    name = " ".join(args)
    matches = _processes(name)
    if not matches:
        return ok(f"{name} is not running", app=name, running=False, pids=[])
    return ok(
        f"{name} is running (pids {', '.join(str(proc.pid) for proc in matches)})",
        app=name,
        running=True,
        pids=[proc.pid for proc in matches],
    )


def dispatch(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: app open|quit|activate|front|running")
    action = args[0].lower()
    rest = args[1:]
    if action == "open":
        return open_app(rest, ctx)
    if action == "quit":
        return quit_app(rest, ctx)
    if action == "activate":
        return activate_app(rest, ctx)
    if action == "front":
        return front(rest, ctx)
    if action == "running":
        return running(rest, ctx)
    return fail(f"unknown app action {action!r}")
