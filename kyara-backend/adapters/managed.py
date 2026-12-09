"""Managed browser sessions: one known instance per browser, with an explicit profile.

Kyara can only drive tabs, navigation and media through the Chrome DevTools
Protocol, which requires the browser to have been started with
``--remote-debugging-port``. A browser the user opened normally does not expose
that port, so it cannot be controlled this way.

This module keeps that distinction honest: it attaches to a debugging endpoint
only when one already exists, otherwise it launches a dedicated profile and
records which instance it owns. It never claims to control the user's everyday
session.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

from . import browser as browser_adapter
from . import cdp

PORTS: dict[str, int] = {"chrome": 9222, "edge": 9223, "brave": 9224}
STATE_FILE = Path(__file__).resolve().parent.parent / "logs" / "managed_browsers.json"
LAUNCH_TIMEOUT = 8.0


def _port_open(port: int, timeout: float = 0.6) -> bool:
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        return sock.connect_ex(("127.0.0.1", port)) == 0
    finally:
        sock.close()


def _load() -> dict[str, Any]:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(data: dict[str, Any]) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


def _record(browser: str, **fields: Any) -> dict[str, Any]:
    data = _load()
    entry = data.get(browser) or {}
    entry.update(fields)
    entry["browser"] = browser
    data[browser] = entry
    _save(data)
    return entry


def _profile_dir(browser: str) -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or ".")
    path = base / "Kyara" / f"cdp-{browser}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _identity(port: int) -> dict[str, Any] | None:
    """Which browser owns ``port``, per its own /json/version report."""
    try:
        info = cdp.version(port)
    except cdp.CDPError:
        return None
    product = str(info.get("Browser") or "")
    lowered = product.lower()
    for name in PORTS:
        spec = browser_adapter.BROWSERS.get(name) or {}
        marker = str(spec.get("process") or name).lower()
        if marker and marker in lowered:
            return {"browser": name, "product": product, "port": port}
    if "chrome" in lowered:
        return {"browser": "chrome", "product": product, "port": port}
    if "edg" in lowered:
        return {"browser": "edge", "product": product, "port": port}
    return {"browser": "", "product": product, "port": port}


def owner_pids(port: int) -> set[int]:
    """PIDs that own the browser listening on ``port``, including its child processes.

    Chrome's visible window belongs to a child process, not to the launcher PID, so a
    window search restricted to the launcher PID never finds it.
    """
    try:
        import psutil
    except Exception:
        return set()
    roots: set[int] = set()
    try:
        for conn in psutil.net_connections(kind="tcp"):
            if not conn.laddr or conn.laddr.port != port:
                continue
            if conn.status != psutil.CONN_LISTEN or not conn.pid:
                continue
            roots.add(int(conn.pid))
    except Exception:
        pass
    if not roots:
        for entry in _load().values():
            if entry.get("port") == port and entry.get("pid"):
                roots.add(int(entry["pid"]))
    pids = set(roots)
    for pid in list(roots):
        try:
            for child in psutil.Process(pid).children(recursive=True):
                pids.add(child.pid)
        except Exception:
            continue
    return pids


def status(browser: str | None = None) -> dict[str, Any]:
    """Report every debugging endpoint Kyara can see, and who owns it."""
    found: list[dict[str, Any]] = []
    for name, port in PORTS.items():
        if not _port_open(port):
            continue
        ident = _identity(port) or {"browser": name, "product": "", "port": port}
        entry = _load().get(name) or {}
        managed = bool(entry.get("port") == port)
        found.append(
            {
                **ident,
                "managed": managed,
                "owner": "kyara-managed" if managed else "external",
                "profile": entry.get("profile", ""),
                "pid": entry.get("pid", 0),
            }
        )
    if browser:
        name = browser_adapter.normalise(browser) or browser
        return {
            "ok": True,
            "browser": name,
            "port": PORTS.get(name, 0),
            "listening": _port_open(PORTS.get(name, 0)) if name in PORTS else False,
            "sessions": [s for s in found if s.get("browser") == name],
            "all": found,
        }
    return {"ok": True, "sessions": found}


def attach(browser: str = "chrome") -> dict[str, Any]:
    """Return a usable debugging endpoint for ``browser``, launching one if needed."""
    name = browser_adapter.normalise(browser) or ""
    if name not in PORTS:
        return {"ok": False, "message": browser_adapter.unavailable_reason(str(browser))}
    info = browser_adapter.resolve(name)
    if info is None:
        return {"ok": False, "message": browser_adapter.unavailable_reason(name)}
    port = PORTS[name]

    if _port_open(port):
        ident = _identity(port) or {}
        owner = ident.get("browser") or ""
        if owner and owner != name:
            return {
                "ok": False,
                "message": (
                    f"port {port} is already used by {ident.get('product') or owner}, "
                    f"not {info['label']}; refusing to control the wrong browser"
                ),
                "port": port,
            }
        entry = _load().get(name) or {}
        managed = bool(entry.get("port") == port)
        return {
            "ok": True,
            "browser": name,
            "label": info["label"],
            "port": port,
            "attached": True,
            "managed": managed,
            "owner": "kyara-managed" if managed else "external",
            "profile": entry.get("profile", ""),
            "product": ident.get("product", ""),
            "message": (
                f"attached to the Kyara-managed {info['label']} session on {port}"
                if managed
                else f"attached to an existing {info['label']} debugging session on {port} "
                "(not launched by Kyara; this is not your everyday profile)"
            ),
        }

    profile = _profile_dir(name)
    args = [
        info["exe"],
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-session-crashed-bubble",
        "--disable-features=InfiniteSessionRestore",
        "--autoplay-policy=no-user-gesture-required",
        "about:blank",
    ]
    proc = None
    proc_pid = 0
    try:
        # Launch directly on the user's interactive desktop WinSta0\Default
        import ctypes
        import ctypes.wintypes

        k32 = ctypes.windll.kernel32

        class _STARTUPINFO(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.wintypes.DWORD),
                ("lpReserved", ctypes.c_wchar_p),
                ("lpDesktop", ctypes.c_wchar_p),
                ("lpTitle", ctypes.c_wchar_p),
                ("dwX", ctypes.wintypes.DWORD),
                ("dwY", ctypes.wintypes.DWORD),
                ("dwXSize", ctypes.wintypes.DWORD),
                ("dwYSize", ctypes.wintypes.DWORD),
                ("dwXCountChars", ctypes.wintypes.DWORD),
                ("dwYCountChars", ctypes.wintypes.DWORD),
                ("dwFillAttribute", ctypes.wintypes.DWORD),
                ("dwFlags", ctypes.wintypes.DWORD),
                ("wShowWindow", ctypes.wintypes.WORD),
                ("cbReserved2", ctypes.wintypes.WORD),
                ("lpReserved2", ctypes.c_void_p),
                ("hStdInput", ctypes.wintypes.HANDLE),
                ("hStdOutput", ctypes.wintypes.HANDLE),
                ("hStdError", ctypes.wintypes.HANDLE),
            ]

        class _PROCESS_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("hProcess", ctypes.wintypes.HANDLE),
                ("hThread", ctypes.wintypes.HANDLE),
                ("dwProcessId", ctypes.wintypes.DWORD),
                ("dwThreadId", ctypes.wintypes.DWORD),
            ]

        si = _STARTUPINFO()
        si.cb = ctypes.sizeof(_STARTUPINFO)
        si.lpDesktop = r"WinSta0\Default"
        pi = _PROCESS_INFORMATION()
        cmd = subprocess.list2cmdline(args)
        if k32.CreateProcessW(None, cmd, None, None, False, 0, None, None, ctypes.byref(si), ctypes.byref(pi)):
            proc_pid = int(pi.dwProcessId)
            k32.CloseHandle(pi.hThread)
            k32.CloseHandle(pi.hProcess)
        else:
            proc = subprocess.Popen(args, close_fds=True)
            proc_pid = proc.pid
    except Exception:
        try:
            proc = subprocess.Popen(args, close_fds=True)
            proc_pid = proc.pid
        except OSError as exc:
            return {"ok": False, "message": f"could not launch {info['label']}: {exc}"}

    deadline = time.monotonic() + LAUNCH_TIMEOUT
    while time.monotonic() < deadline:
        if _port_open(port):
            ident = _identity(port) or {}
            _record(
                name,
                port=port,
                profile=str(profile),
                pid=proc_pid,
                product=ident.get("product", ""),
                launched_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
            )
            return {
                "ok": True,
                "browser": name,
                "label": info["label"],
                "port": port,
                "attached": False,
                "managed": True,
                "owner": "kyara-managed",
                "profile": str(profile),
                "pid": proc_pid,
                "product": ident.get("product", ""),
                "message": (
                    f"launched a managed {info['label']} profile on {port}; "
                    "this is a separate profile, not your everyday session"
                ),
            }
        if proc and proc.poll() is not None and not _port_open(port):
            return {
                "ok": False,
                "message": f"{info['label']} exited prematurely with code {proc.returncode}",
                "port": port,
            }
        time.sleep(0.25)
    if proc:
        try:
            proc.terminate()
        except Exception:
            pass
    elif proc_pid:
        try:
            import psutil
            p = psutil.Process(proc_pid)
            p.terminate()
        except Exception:
            pass
    return {
        "ok": False,
        "message": f"{info['label']} did not expose a debugging port within {LAUNCH_TIMEOUT:.0f}s",
        "port": port,
    }


def session(browser: str = "chrome") -> tuple[dict[str, Any], cdp.BrowserSession | None]:
    """Attach and open a browser-level CDP session in one step."""
    info = attach(browser)
    if not info.get("ok"):
        return info, None
    try:
        return info, cdp.open_browser_session(int(info["port"]))
    except cdp.CDPError as exc:
        return {**info, "ok": False, "message": str(exc)}, None
