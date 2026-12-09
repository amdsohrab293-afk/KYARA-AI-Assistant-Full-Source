from __future__ import annotations

import os
import socket
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Any

DEBUG_PORT = 9222

BROWSERS: dict[str, dict[str, Any]] = {
    "chrome": {
        "label": "Chrome",
        "exe": [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        ],
        "process": "chrome",
        "titles": ("google chrome",),
    },
    "edge": {
        "label": "Edge",
        "exe": [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ],
        "process": "msedge",
        "titles": ("microsoft edge", " - edge"),
    },
    "brave": {
        "label": "Brave",
        "exe": [
            r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
            r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
            os.path.expandvars(
                r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"
            ),
        ],
        "process": "brave",
        "titles": ("brave",),
    },
}

ALIASES = {
    "google chrome": "chrome",
    "chrome": "chrome",
    "msedge": "edge",
    "microsoft edge": "edge",
    "edge": "edge",
    "brave browser": "brave",
    "brave": "brave",
}

SITE_TITLES = {
    "youtube.com": ("youtube",),
    "google.com": ("google",),
    "gmail.com": ("gmail", "inbox"),
    "mail.google.com": ("gmail", "inbox"),
    "github.com": ("github",),
    "chatgpt.com": ("chatgpt",),
}


def normalise(name: str | None) -> str | None:
    if not name:
        return None
    key = " ".join(str(name).strip().lower().split())
    return ALIASES.get(key)


def resolve(name: str) -> dict[str, Any] | None:
    spec = BROWSERS.get(name)
    if not spec:
        return None
    for candidate in spec["exe"]:
        path = Path(candidate)
        if path.is_file():
            return {
                "name": name,
                "label": spec["label"],
                "exe": str(path),
                "process": spec["process"],
                "titles": spec["titles"],
            }
    return None


def installed() -> list[str]:
    return [name for name in BROWSERS if resolve(name)]


def unavailable_reason(name: str) -> str:
    spec = BROWSERS.get(name)
    if not spec:
        return f"unknown browser {name!r}; known: {', '.join(BROWSERS)}"
    return (
        f"{spec['label']} is not installed on this machine "
        f"(checked {len(spec['exe'])} locations); installed: {', '.join(installed()) or 'none'}"
    )


def _port_open(port: int = DEBUG_PORT) -> bool:
    sock = socket.socket()
    sock.settimeout(0.6)
    try:
        return sock.connect_ex(("127.0.0.1", port)) == 0
    finally:
        sock.close()


def ensure_debug(browser: str = "chrome", port: int = DEBUG_PORT, url: str = "about:blank") -> dict[str, Any]:
    """Make sure a debugging-enabled instance of ``browser`` is listening on ``port``."""
    info = resolve(browser)
    if info is None:
        return {"ok": False, "message": unavailable_reason(browser)}
    if _port_open(port):
        return {"ok": True, "message": f"debugging already listening on {port}", "port": port}
    profile = Path(os.environ.get("TEMP", ".")) / f"kyara-cdp-{browser}"
    profile.mkdir(parents=True, exist_ok=True)
    args = [
        info["exe"],
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--autoplay-policy=no-user-gesture-required",
        url,
    ]
    try:
        # Use CREATE_NEW_CONSOLE and Winsta0\Default so the debug-enabled browser spawns on the user's
        # visible desktop, not on the agent's isolated exebox desktop.
        si = subprocess.STARTUPINFO()
        si.lpDesktop = r"Winsta0\Default"
        subprocess.Popen(
            args,
            close_fds=True,
            startupinfo=si,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
    except OSError as exc:
        return {"ok": False, "message": f"could not launch {info['label']}: {exc}"}
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        if _port_open(port):
            return {"ok": True, "message": f"{info['label']} debugging on {port}", "port": port}
        time.sleep(0.4)
    return {"ok": False, "message": f"{info['label']} did not expose a debugging port within 20s"}


def _site_hints(url: str) -> tuple[str, ...] | None:
    host = urllib.parse.urlparse(url).netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    return SITE_TITLES.get(host)


def title_matches(window_title: str, page_title: str) -> bool:
    """True when a window title plausibly shows the page the CDP tab reports."""
    window = " ".join((window_title or "").lower().split())
    page = " ".join((page_title or "").lower().split())
    if not window or not page:
        return False
    if page in window:
        return True
    head = page[:24].strip()
    return bool(head) and head in window


def _windows() -> list[dict[str, Any]]:
    try:
        import ctypes

        u32 = ctypes.windll.user32
        h_input = u32.OpenInputDesktop(0, False, 0x01FF)
        if h_input:
            u32.SetThreadDesktop(h_input)
    except Exception:
        pass
    try:
        import win32gui
    except ImportError:
        return []
    found: list[dict[str, Any]] = []

    def callback(hwnd: int, _extra: Any) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd) or ""
        if title:
            found.append({"hwnd": hwnd, "title": title})
        return True

    try:
        win32gui.EnumWindows(callback, None)
    except Exception:
        return []
    return found


def _pid_of(hwnd: int) -> int:
    try:
        import win32process

        _thread, pid = win32process.GetWindowThreadProcessId(hwnd)
        return int(pid)
    except Exception:
        return 0


def _process_name(pid: int) -> str:
    if not pid:
        return ""
    try:
        import psutil

        return psutil.Process(pid).name().lower()
    except Exception:
        pass
    try:
        import subprocess as sp

        out = sp.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            timeout=2,
        ).stdout.decode("utf-8", "replace")
        first = out.strip().splitlines()[0] if out.strip() else ""
        return first.split(",")[0].strip('"').lower()
    except Exception:
        return ""


_IGNORE_TITLES = {"restore pages?", "default ime", "msctfime ui"}


def find_window(
    browser: str,
    url: str | None = None,
    pid: int | None = None,
    pids: set[int] | None = None,
    strict: bool = False,
) -> dict[str, Any] | None:
    """Find a window belonging to ``browser`` (and optionally showing ``url``'s site or matching ``pid``).

    ``pids`` restricts the search to a known process set (a managed session's tree).
    ``strict`` refuses to fall back to a window whose title does not match the site.
    """
    info = resolve(browser)
    if info is None:
        return None
    hints = _site_hints(url) if url else None
    owned: list[dict[str, Any]] = []
    for window in _windows():
        title = window["title"]
        lowered = title.lower().strip()
        if lowered in _IGNORE_TITLES or not lowered:
            continue
        w_pid = _pid_of(window["hwnd"])
        if pid and w_pid != pid:
            continue
        if pids is not None and w_pid not in pids:
            continue
        name = _process_name(w_pid)
        if name:
            if info["process"] not in name:
                continue
        elif not any(marker in lowered for marker in info["titles"]):
            continue
        owned.append({**window, "pid": w_pid, "process": name})
    if not owned:
        return None
    if hints:
        for window in owned:
            if any(hint in window["title"].lower() for hint in hints):
                return window
        if strict:
            return None
    for window in owned:
        if any(marker in window["title"].lower() for marker in info["titles"]):
            return window
    return owned[0]


def foreground() -> dict[str, Any]:
    """Return the window Windows currently treats as foreground."""
    try:
        import ctypes

        u32 = ctypes.windll.user32
        hwnd = int(u32.GetForegroundWindow() or 0)
        pid = ctypes.c_ulong()
        if hwnd:
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        buf = ctypes.create_unicode_buffer(512)
        if hwnd:
            u32.GetWindowTextW(hwnd, buf, 512)
        return {"hwnd": hwnd, "pid": int(pid.value), "title": buf.value}
    except Exception:
        return {"hwnd": 0, "pid": 0, "title": ""}


def focus_window(hwnd: int, timeout: float = 1.5) -> bool:
    """Raise ``hwnd`` to the foreground and confirm it actually got there.

    Windows refuses ``SetForegroundWindow`` from a background process, so the
    call is made with the foreground thread's input attached and an ALT nudge,
    then retried briefly. The return value is the verified foreground state, not
    a guess: a window that is merely visible but still behind returns ``False``.
    """
    try:
        import ctypes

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
            if u32.IsIconic(hwnd):
                u32.ShowWindow(hwnd, 9)
            else:
                u32.ShowWindow(hwnd, 5)

            current = int(u32.GetForegroundWindow() or 0)
            if current == hwnd:
                return True

            target_thread = u32.GetWindowThreadProcessId(hwnd, None)
            current_thread = u32.GetWindowThreadProcessId(current, None) if current else 0
            mine = k32.GetCurrentThreadId()
            attached: list[int] = []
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

            # ALT press releases the foreground lock for the next attempt.
            u32.keybd_event(0x12, 0, 0, 0)
            u32.keybd_event(0x12, 0, 2, 0)
            time.sleep(0.12 if attempt < 4 else 0.25)

        return int(u32.GetForegroundWindow() or 0) == hwnd
    except Exception:
        return False


def open_url(url: str, browser: str | None = None) -> dict[str, Any]:
    """Open ``url`` in the requested browser, never substituting the default one."""
    if browser:
        name = normalise(browser)
        if name is None:
            return {"ok": False, "message": unavailable_reason(str(browser))}
        info = resolve(name)
        if info is None:
            return {"ok": False, "message": unavailable_reason(name)}
        existing = find_window(name, url, strict=True)
        if existing is not None:
            focus_window(existing["hwnd"])
            return {
                "ok": True,
                "message": f"focused existing {existing['title'][:70]}",
                "browser": name,
                "url": url,
                "focused": True,
                "pid": existing["pid"],
                "process": existing["process"],
            }
        try:
            # Use cmd /c start to route through the Windows shell — this ensures the
            # browser opens on the user's visible desktop, not the agent's exebox desktop.
            subprocess.Popen(
                ["cmd", "/c", "start", "", info["exe"], url],
                close_fds=True,
                shell=False,
            )
        except OSError as exc:
            return {"ok": False, "message": f"could not launch {info['label']}: {exc}"}
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            window = find_window(name, url, strict=True)
            if window is not None:
                focus_window(window["hwnd"])
                return {
                    "ok": True,
                    "message": f"opened {url} in {info['label']}",
                    "browser": name,
                    "url": url,
                    "focused": False,
                    "pid": window["pid"],
                    "process": window["process"],
                }
            time.sleep(0.3)
        return {
            "ok": False,
            "message": f"{info['label']} launched but no matching window appeared within 8s",
            "browser": name,
            "url": url,
        }

    existing = None
    for name in installed():
        existing = find_window(name, url, strict=True)
        if existing is not None:
            break
    if existing is not None:
        focused = focus_window(existing["hwnd"])
        return {
            "ok": True,
            "verified": True,
            "message": (
                f"focused existing {existing['title'][:70]}"
                if focused
                else f"found existing {existing['title'][:70]} but could not raise it"
            ),
            "browser": None,
            "url": url,
            "focused": focused,
            "pid": existing["pid"],
            "process": existing["process"],
        }
    try:
        subprocess.Popen(["cmd", "/c", "start", "", url], shell=False)
    except OSError as exc:
        return {"ok": False, "message": f"could not open {url}: {exc}"}
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        for name in installed():
            window = find_window(name, url, strict=True)
            if window is not None:
                focus_window(window["hwnd"])
                return {
                    "ok": True,
                    "verified": True,
                    "message": f"opened {url} and confirmed {window['title'][:70]}",
                    "browser": name,
                    "url": url,
                    "focused": True,
                    "pid": window["pid"],
                    "process": window["process"],
                }
        time.sleep(0.3)
    return {
        "ok": False,
        "verified": False,
        "message": f"sent {url} to the default browser but no matching window appeared within 8s",
        "browser": None,
        "url": url,
    }
