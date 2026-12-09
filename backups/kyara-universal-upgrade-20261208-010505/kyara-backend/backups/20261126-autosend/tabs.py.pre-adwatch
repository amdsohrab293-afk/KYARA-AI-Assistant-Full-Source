"""Tab and navigation control over CDP, verified against the real page."""

from __future__ import annotations

import time
import urllib.parse
from typing import Any

from . import cdp, managed

SEARCH_ENGINES = {
    "google": "https://www.google.com/search?q={q}",
    "bing": "https://www.bing.com/search?q={q}",
    "duckduckgo": "https://duckduckgo.com/?q={q}",
    "youtube": "https://www.youtube.com/results?search_query={q}",
}

_READ_JS = "(() => ({url: location.href, title: document.title, ready: document.readyState}))()"


def _pick(targets: list[dict[str, Any]], which: str | int | None) -> dict[str, Any] | None:
    if not targets:
        return None
    if which is None:
        return targets[0]
    if isinstance(which, int) or (isinstance(which, str) and which.isdigit()):
        index = int(which)
        return targets[index] if 0 <= index < len(targets) else None
    needle = str(which).lower()
    for target in targets:
        if needle in (target.get("url") or "").lower() or needle in (target.get("title") or "").lower():
            return target
    return None


def _page_read(port: int, target_id: str) -> dict[str, Any]:
    try:
        with cdp.page_session(target_id, port) as page:
            data = page.eval(_READ_JS)
    except cdp.CDPError as exc:
        return {"ok": False, "message": str(exc)}
    return {"ok": True, **(data or {})}


def list_tabs(browser: str = "chrome") -> dict[str, Any]:
    info, session = managed.session(browser)
    if session is None:
        return info
    try:
        with session:
            targets = session.targets()
    except cdp.CDPError as exc:
        return {**info, "ok": False, "message": str(exc)}
    tabs = [
        {"index": i, "id": t.get("targetId"), "url": t.get("url"), "title": t.get("title")}
        for i, t in enumerate(targets)
    ]
    return {**info, "ok": True, "tabs": tabs, "count": len(tabs)}


def read(browser: str = "chrome", which: str | int | None = None) -> dict[str, Any]:
    info, session = managed.session(browser)
    if session is None:
        return info
    try:
        with session:
            target = _pick(session.targets(), which)
    except cdp.CDPError as exc:
        return {**info, "ok": False, "message": str(exc)}
    if target is None:
        return {**info, "ok": False, "message": "no matching tab"}
    page = _page_read(int(info["port"]), str(target.get("targetId")))
    if not page.get("ok"):
        return {**info, "ok": False, "message": page.get("message", "could not read page")}
    return {
        **info,
        "ok": True,
        "url": page.get("url"),
        "title": page.get("title"),
        "ready": page.get("ready"),
    }


def navigate(browser: str, url: str, timeout: float = 8.0) -> dict[str, Any]:
    target_url = url if url.lower().startswith(("http://", "https://", "about:")) else f"https://{url}"
    info, session = managed.session(browser)
    if session is None:
        return info
    try:
        with session:
            target = _pick(session.targets(), None)
            if target is None:
                created = session.new_tab(target_url)
                target_id = str(created.get("targetId") or "")
            else:
                target_id = str(target.get("targetId") or "")
                session.activate_tab(target_id)
    except cdp.CDPError as exc:
        return {**info, "ok": False, "message": str(exc)}
    if not target_id:
        return {**info, "ok": False, "message": "could not obtain a tab to navigate"}

    port = int(info["port"])
    try:
        with cdp.page_session(target_id, port) as page:
            page.call("Page.enable")
            page.call("Page.navigate", {"url": target_url})
    except cdp.CDPError as exc:
        return {**info, "ok": False, "message": f"navigation failed: {exc}"}

    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    requested_host = urllib.parse.urlparse(target_url).netloc.lower().removeprefix("www.")
    time.sleep(0.3)
    while time.monotonic() < deadline:
        last = _page_read(port, target_id)
        if last.get("ok"):
            current = str(last.get("url") or "")
            ready = str(last.get("ready") or "")
            if current.startswith("http") and current != "about:blank":
                final_host = urllib.parse.urlparse(current).netloc.lower().removeprefix("www.")
                redirected = bool(requested_host) and requested_host not in final_host
                if (requested_host and requested_host in final_host) or ready in {"interactive", "complete"}:
                    return {
                        **info,
                        "ok": True,
                        "url": current,
                        "title": last.get("title"),
                        "requested": target_url,
                        "redirected": redirected,
                        "message": (
                            f"navigated to {current} (redirected from {requested_host})"
                            if redirected
                            else f"navigated to {current}"
                        ),
                    }
        time.sleep(0.25)
    if last.get("ok"):
        current = str(last.get("url") or "")
        if current.startswith("http") and current != "about:blank":
            final_host = urllib.parse.urlparse(current).netloc.lower().removeprefix("www.")
            if requested_host in final_host or not requested_host:
                return {
                    **info,
                    "ok": True,
                    "url": current,
                    "title": last.get("title"),
                    "requested": target_url,
                    "redirected": False,
                    "message": f"navigated to {current}",
                }
    return {
        **info,
        "ok": False,
        "message": f"navigation did not reach {target_url} within {timeout:.0f}s",
        "url": last.get("url"),
        "title": last.get("title"),
    }


def new_tab(browser: str, url: str = "about:blank") -> dict[str, Any]:
    target_url = url if url.lower().startswith(("http://", "https://", "about:")) else f"https://{url}"
    info, session = managed.session(browser)
    if session is None:
        return info
    try:
        with session:
            created = session.new_tab(target_url)
    except cdp.CDPError as exc:
        return {**info, "ok": False, "message": str(exc)}
    return {
        **info,
        "ok": bool(created.get("targetId")),
        "id": created.get("targetId"),
        "url": target_url,
        "message": f"opened a new tab at {target_url}",
    }


def switch_tab(browser: str, which: str | int) -> dict[str, Any]:
    info, session = managed.session(browser)
    if session is None:
        return info
    try:
        with session:
            target = _pick(session.targets(), which)
            if target is None:
                return {**info, "ok": False, "message": f"no tab matching {which!r}"}
            session.activate_tab(str(target.get("targetId") or ""))
    except cdp.CDPError as exc:
        return {**info, "ok": False, "message": str(exc)}
    return {
        **info,
        "ok": True,
        "url": target.get("url"),
        "title": target.get("title"),
        "message": f"switched to {target.get('title') or target.get('url')}",
    }


def step_tab(browser: str, delta: int) -> dict[str, Any]:
    """Move to the next (+1) or previous (-1) tab in the target list."""
    info, session = managed.session(browser)
    if session is None:
        return info
    try:
        with session:
            targets = session.targets()
            if len(targets) < 2:
                return {**info, "ok": False, "message": "only one tab is open"}
            index = 0
            for i, target in enumerate(targets):
                if target.get("attached") or target.get("active"):
                    index = i
                    break
            index = (index + delta) % len(targets)
            target = targets[index]
            session.activate_tab(str(target.get("targetId") or ""))
    except cdp.CDPError as exc:
        return {**info, "ok": False, "message": str(exc)}
    return {
        **info,
        "ok": True,
        "index": index,
        "url": target.get("url"),
        "title": target.get("title"),
        "message": f"switched to {target.get('title') or target.get('url')}",
    }


def close_tab(browser: str, which: str | int | None = None) -> dict[str, Any]:
    info, session = managed.session(browser)
    if session is None:
        return info
    try:
        with session:
            targets = session.targets()
            if len(targets) <= 1:
                return {**info, "ok": False, "message": "refusing to close the last tab"}
            target = _pick(targets, which)
            if target is None:
                return {**info, "ok": False, "message": f"no tab matching {which!r}"}
            session.close_tab(str(target.get("targetId") or ""))
    except cdp.CDPError as exc:
        return {**info, "ok": False, "message": str(exc)}
    return {
        **info,
        "ok": True,
        "closed": target.get("title") or target.get("url"),
        "message": f"closed {target.get('title') or target.get('url')}",
    }


def _history(browser: str, delta: int) -> dict[str, Any]:
    info, session = managed.session(browser)
    if session is None:
        return info
    try:
        with session:
            target = _pick(session.targets(), None)
    except cdp.CDPError as exc:
        return {**info, "ok": False, "message": str(exc)}
    if target is None:
        return {**info, "ok": False, "message": "no tab"}
    port = int(info["port"])
    target_id = str(target.get("targetId") or "")
    try:
        with cdp.page_session(target_id, port) as page:
            history = page.call("Page.getNavigationHistory")
            entries = history.get("entries") or []
            index = int(history.get("currentIndex") or 0)
            wanted = index + delta
            if wanted < 0 or wanted >= len(entries):
                direction = "back" if delta < 0 else "forward"
                return {
                    **info,
                    "ok": False,
                    "message": f"cannot go {direction}: no history entry in that direction",
                    "url": (entries[index].get("url") if entries else ""),
                }
            page.call("Page.navigateToHistoryEntry", {"entryId": entries[wanted]["id"]})
    except cdp.CDPError as exc:
        return {**info, "ok": False, "message": str(exc)}
    time.sleep(1.2)
    after = _page_read(port, target_id)
    expected = entries[wanted].get("url") if entries else ""
    current = str(after.get("url") or "")
    moved = bool(current) and (current == expected or current.rstrip("/") == str(expected).rstrip("/"))
    return {
        **info,
        "ok": moved,
        "url": current,
        "title": after.get("title"),
        "message": (
            f"moved to {current}"
            if moved
            else f"history did not move (still {current})"
        ),
    }


def back(browser: str = "chrome") -> dict[str, Any]:
    return _history(browser, -1)


def forward(browser: str = "chrome") -> dict[str, Any]:
    return _history(browser, 1)


def refresh(browser: str = "chrome") -> dict[str, Any]:
    info, session = managed.session(browser)
    if session is None:
        return info
    try:
        with session:
            target = _pick(session.targets(), None)
    except cdp.CDPError as exc:
        return {**info, "ok": False, "message": str(exc)}
    if target is None:
        return {**info, "ok": False, "message": "no tab"}
    port = int(info["port"])
    target_id = str(target.get("targetId") or "")
    try:
        with cdp.page_session(target_id, port) as page:
            page.call("Page.reload", {"ignoreCache": False})
    except cdp.CDPError as exc:
        return {**info, "ok": False, "message": str(exc)}
    time.sleep(1.5)
    after = _page_read(port, target_id)
    return {
        **info,
        "ok": bool(after.get("ok")),
        "url": after.get("url"),
        "title": after.get("title"),
        "message": f"reloaded {after.get('url')}",
    }


def search(browser: str, query: str, engine: str = "google") -> dict[str, Any]:
    template = SEARCH_ENGINES.get((engine or "google").lower())
    if template is None:
        return {
            "ok": False,
            "message": f"unknown search engine {engine!r}; known: {', '.join(SEARCH_ENGINES)}",
        }
    url = template.format(q=urllib.parse.quote_plus(query))
    result = navigate(browser, url)
    if result.get("ok"):
        result["message"] = f"searched {engine} for {query!r}"
    return result
