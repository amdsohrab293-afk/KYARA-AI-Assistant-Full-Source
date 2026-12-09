"""Windows Settings navigation through ms-settings URIs."""

from __future__ import annotations

import subprocess
from typing import Any

from . import apps
from .util import fail, ok, require_windows

PAGES: dict[str, str] = {
    "home": "ms-settings:",
    "system": "ms-settings:system",
    "display": "ms-settings:display",
    "sound": "ms-settings:sound",
    "bluetooth": "ms-settings:bluetooth",
    "network": "ms-settings:network",
    "personalization": "ms-settings:personalization",
    "update": "ms-settings:windowsupdate",
    "power": "ms-settings:powersleep",
    "about": "ms-settings:about",
    "apps": "ms-settings:appsfeatures",
}

PROCESS = "SystemSettings.exe"


def _windows() -> list[tuple[int, str]]:
    try:
        pids = {proc.pid for proc in apps._processes(PROCESS)}
    except Exception:
        return []
    if not pids:
        return []
    try:
        return apps._windows_for_pids(pids)
    except Exception:
        return []


def verify() -> dict[str, Any]:
    """Report whether Settings has a visible window, with its titles."""
    windows = _windows()
    return {"ok": bool(windows), "pages_open": [title for _hwnd, title in windows]}


def open_page(page: str) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    key = (page or "").strip().lower()
    uri = PAGES.get(key)
    if not uri:
        return fail(
            f"unsupported settings page {page!r}; known: {', '.join(sorted(PAGES))}",
            page=key,
            known=sorted(PAGES),
        )
    existing = _windows()
    if existing and key == "home":
        hwnd, title = existing[0]
        focused = apps._activate_window(hwnd)
        return ok(
            f"focused the open Settings window {title!r}" if focused else f"Settings is already open ({title!r})",
            page=key,
            uri=uri,
            reused=True,
            activated=focused,
            verified=focused,
        )
    try:
        subprocess.Popen(
            ["cmd", "/c", "start", "", uri],
            close_fds=True,
            shell=False,
        )
    except OSError as exc:
        return fail(f"could not open {uri}: {exc}", page=key, uri=uri)
    state = verify()
    return ok(
        f"opened settings page {key}",
        page=key,
        uri=uri,
        reused=bool(existing),
        verified=state["ok"],
        pages_open=state["pages_open"],
    )


def dispatch(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail(f"usage: settings open PAGE ({', '.join(sorted(PAGES))})")
    action = args[0].lower()
    if action == "open":
        return open_page(" ".join(args[1:]))
    if action == "verify":
        return verify()
    return fail(f"unknown settings action {action!r}")
