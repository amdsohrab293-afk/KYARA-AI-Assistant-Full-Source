from __future__ import annotations

import asyncio
import re
import subprocess
import time
import urllib.parse
import urllib.request
from typing import Any

import uia

BROWSER_HINTS = ("chrome", "edge", "firefox", "brave", "opera")
WHATSAPP_TITLES = ("whatsapp",)
_VIDEO_ID = re.compile(r'"videoId":"([A-Za-z0-9_-]{11})"')


def _result(ok: bool, message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": ok, "message": message, **extra}


def _open_url(url: str) -> None:
    subprocess.Popen(["cmd", "/c", "start", "", url], shell=False)


async def _find_window(titles: tuple[str, ...], timeout: float) -> dict[str, Any] | None:
    deadline = time.monotonic() + timeout
    while True:
        listing = await uia.windows(60)
        for window in listing.get("windows", []) if isinstance(listing, dict) else []:
            title = (window.get("title") or "").lower()
            if any(hint in title for hint in titles):
                return window
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(0.4)


def _resolve_video(title: str) -> str | None:
    url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(title)
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=12) as response:
            html = response.read().decode("utf-8", "replace")
    except Exception:
        return None
    match = _VIDEO_ID.search(html)
    return match.group(1) if match else None


async def _wait_title_change(before: str, timeout: float) -> bool:
    """True once the YouTube window title differs from ``before``."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        listing = await uia.windows(60)
        for window in listing.get("windows", []) if isinstance(listing, dict) else []:
            current = (window.get("title") or "").strip()
            if "youtube" in current.lower() and current != before:
                return True
        await asyncio.sleep(0.4)
    return False


async def _verify_playback(title: str, video: str | None, timeout: float) -> dict[str, Any]:
    """Poll for a real playback signal instead of trusting one control."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        paused = await uia.wait_for("youtube", "pause", timeout=1.5)
        if paused.get("ok"):
            return {"ok": True, "signal": "pause-control"}
        listing = await uia.windows(60)
        for window in listing.get("windows", []) if isinstance(listing, dict) else []:
            current = (window.get("title") or "").strip()
            lowered = current.lower()
            if "results" in lowered or lowered in {"youtube", "youtube - google chrome"}:
                continue
            if lowered.endswith("- youtube") and len(current) > len("- youtube") + 2:
                return {"ok": True, "signal": "window-title", "window": current[:120]}
        await asyncio.sleep(0.5)
    return {"ok": False, "signal": None}


async def youtube_play(query: str, timeout: float = 20.0, browser: str = "") -> dict[str, Any]:
    """Play one result, reusing an existing YouTube window when there is one."""
    title = (query or "").strip()
    if not title:
        return _result(False, "a song or video title is required")
    from adapters import browser as browser_adapter

    wanted = browser_adapter.normalise(browser) if browser else None
    if browser and wanted is None:
        return _result(False, browser_adapter.unavailable_reason(str(browser)), query=title)
    if wanted and browser_adapter.resolve(wanted) is None:
        return _result(False, browser_adapter.unavailable_reason(wanted), query=title)
    video = await asyncio.to_thread(_resolve_video, title)
    results_url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(title)
    url = f"https://www.youtube.com/watch?v={video}" if video else results_url

    if wanted:
        opened = await asyncio.to_thread(browser_adapter.open_url, url, wanted)
        if not opened.get("ok"):
            return _result(False, opened.get("message", "could not open browser"), query=title)
        window_name = str(opened.get("message") or "")
        playing = await _verify_playback(title, video, timeout=18.0)
        return _result(
            bool(playing.get("ok")),
            f"playing {title}" if playing.get("ok") else "opened the watch page but playback could not be verified",
            query=title,
            window=window_name[:120],
            video=video,
            verified=playing.get("signal"),
            browser=wanted,
            reused=bool(opened.get("focused")),
        )

    existing = await _find_window(("youtube",), 1.0)
    reused = existing is not None
    navigated_ok = False
    if existing is not None:
        window_name = existing["title"]
        focused = await uia.focus("youtube", timeout=6.0)
        if not focused.get("ok"):
            return _result(
                False, f"could not focus YouTube window: {focused.get('message')}", query=title
            )
        navigated = await uia.navigate("youtube", url, timeout=8.0)
        navigated_ok = bool(navigated.get("ok"))
        if navigated_ok:
            changed = await _wait_title_change(window_name, timeout=10.0)
            navigated_ok = changed
        if not navigated_ok:
            try:
                _open_url(url)
            except OSError as exc:
                return _result(False, f"could not open browser: {exc}", query=title)
            await asyncio.sleep(1.5)
    else:
        try:
            _open_url(url)
        except OSError as exc:
            return _result(False, f"could not open browser: {exc}")
        window = await _find_window(("youtube",), timeout)
        if window is None:
            return _result(False, "no YouTube window appeared", query=title)
        window_name = window["title"]
        focused = await uia.focus("youtube", timeout=6.0)
        if not focused.get("ok"):
            return _result(
                False, f"could not focus YouTube window: {focused.get('message')}", query=title
            )

    playing = await _verify_playback(title, video, timeout=18.0)
    if playing.get("ok"):
        return _result(
            True,
            f"playing {title}",
            query=title,
            window=window_name,
            video=video,
            verified=playing["signal"],
            reused=reused,
            navigated=navigated_ok,
        )
    return _result(
        False,
        "opened the watch page but playback could not be verified",
        query=title,
        window=window_name,
        video=video,
        reused=reused,
        navigated=navigated_ok,
    )


async def whatsapp_open(timeout: float = 15.0) -> dict[str, Any]:
    window = await _find_window(WHATSAPP_TITLES, 1.0)
    if window is None:
        # A suspended WhatsApp process can own no visible window: re-activate
        # regardless of process state and wait for the real window to return.
        try:
            subprocess.Popen(["cmd", "/c", "start", "", "whatsapp://"], shell=False)
        except OSError as exc:
            return _result(False, f"could not launch WhatsApp: {exc}")
        window = await _find_window(WHATSAPP_TITLES, max(timeout, 25.0))
    if window is None:
        return _result(False, "WhatsApp did not open; install WhatsApp Desktop or use WhatsApp Web")
    focused = await uia.focus(window["title"], timeout=6.0)
    ok = bool(focused.get("ok"))
    content = await _nudge_accessibility(window["title"])
    return _result(
        ok,
        focused.get("message", "") if ok else "window found but focus failed",
        window=window["title"],
        content_ready=content,
    )


async def _nudge_accessibility(window_title: str, timeout: float = 8.0) -> bool:
    """Wake the WebView2 renderer accessibility tree with a harmless key, then wait for content."""
    try:
        await uia.keys(window_title, "{Esc}", timeout=4.0)
    except Exception:
        pass
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        listing = await uia.read(window_title, 12, 3.0)
        items = listing.get("text") if isinstance(listing, dict) else None
        joined = " ".join(str(t) for t in (items or [])).lower()
        if any(marker in joined for marker in ("search", "chats", "message", "status", "update")):
            return True
        await asyncio.sleep(0.6)
    return False


async def _pick_contact_row(window: str, person: str) -> dict[str, Any]:
    """Click the contact's chat row. Mirror-pane duplicates of the same rect are one element."""
    located = await uia.locate(window, person, kind=None, timeout=6.0, limit=25)
    matches = [m for m in (located.get("matches") or []) if m.get("located")]
    rows = [
        m
        for m in matches
        if "dataitem" in str(m.get("type", "")).lower() or "listitem" in str(m.get("type", "")).lower()
    ]
    unique: list[dict[str, Any]] = []
    for row in rows:
        rect = row.get("rect") or {}
        cx, cy = rect.get("center_x"), rect.get("center_y")
        dup = False
        for kept in unique:
            krect = kept.get("rect") or {}
            if cy is not None and krect.get("center_y") is not None and abs(cy - krect["center_y"]) <= 36:
                dup = True
                break
        if not dup:
            unique.append(row)
    if not unique:
        return _result(
            False,
            f"no conversation matching {person!r} was found; ask the user to confirm the contact",
            status="not_found",
            seen=[str(m.get('type')) for m in matches][:8],
        )
    if len(unique) > 1:
        return _result(
            False,
            f"{len(unique)} different chats match {person!r}; ask the user which one",
            status="ambiguous",
            matches=[u.get("name", "")[:40] for u in unique][:6],
        )
    row = unique[0]
    rect = row.get("rect") or {}
    clicked = await uia.click(window, row.get("name") or person, kind="DataItem", timeout=6.0)
    if not clicked.get("ok"):
        clicked = await uia.click(window, row.get("name") or person, kind=None, timeout=4.0)
    return _result(
        bool(clicked.get("ok")),
        clicked.get("message", "click failed"),
        row=row.get("name", "")[:60],
        rect=rect,
    )


async def whatsapp_menu(contact: str = "") -> dict[str, Any]:
    """Open a chat, click its three-dot menu, read the visible menu items, close with Esc."""
    if contact:
        opened = await whatsapp_open()
        if not opened.get("ok"):
            return _result(False, opened.get("message", "WhatsApp unavailable"), step="open")
        window = opened.get("window") or "WhatsApp"
        if not opened.get("content_ready"):
            return _result(False, "WhatsApp interface not readable", step="accessibility")
        searched = await uia.click(window, "Search or start a new chat", kind=None, timeout=6.0)
        if not searched.get("ok"):
            searched = await uia.click(window, "search", kind=None, timeout=4.0)
        if not searched.get("ok"):
            return _result(False, "could not find the WhatsApp search control", step="search_box")
        typed = await uia.type_text(window, contact, timeout=6.0)
        if not typed.get("ok"):
            return _result(False, f"could not type the contact name: {typed.get('message')}", step="search_type")
        await asyncio.sleep(1.2)
        picked = await _pick_contact_row(window, contact)
        if not picked.get("ok"):
            return _result(False, picked.get("message", "contact pick failed"), step="contact_pick")
    else:
        opened = await whatsapp_open()
        if not opened.get("ok"):
            return _result(False, opened.get("message", "WhatsApp unavailable"), step="open")
        window = opened.get("window") or "WhatsApp"

    located = await uia.locate(window, "Menu", kind=None, timeout=6.0, limit=25)
    matches = [m for m in (located.get("matches") or []) if m.get("located")]
    header = [
        m for m in matches
        if (m.get("rect") or {}).get("center_y") is not None
        and (m.get("rect") or {}).get("center_y", 9999) < 250
    ]
    if not header:
        return _result(False, "no three-dot menu button found in the conversation header", step="menu_locate", matches=[m.get("name", "")[:30] for m in matches][:6])
    target = max(header, key=lambda m: (m.get("rect") or {}).get("center_x") or 0)
    clicked = await uia.click(window, "Menu", kind=None, timeout=5.0)
    if not clicked.get("ok"):
        return _result(False, f"menu click failed: {clicked.get('message')}", step="menu_click")
    await asyncio.sleep(1.0)
    menu_read = await uia.read(window, 30, 4.0)
    items = [str(t) for t in (menu_read.get("text") or [])]
    known = [t for t in items if any(k in t.lower() for k in ("contact info", "select", "mute", "disappearing", "archive", "close", "block", "report"))]
    await uia.keys(window, "{Esc}", timeout=4.0)
    return _result(
        bool(known),
        f"menu opened with {len(known)} recognised item(s)" if known else "menu clicked but items could not be read",
        items=known[:8],
        window=window,
    )


async def whatsapp_compose(
    contact: str,
    message: str,
    send: bool = False,
    menu_first: bool = False,
) -> dict[str, Any]:
    """Open a contact chat and type a message. Sending requires send=True."""
    person = (contact or "").strip()
    body = (message or "").strip()
    if not person:
        return _result(False, "a contact name is required")
    if not body:
        return _result(False, "a message body is required")

    opened = await whatsapp_open()
    if not opened.get("ok"):
        return _result(False, opened.get("message", "WhatsApp unavailable"), contact=person, window=None)
    window = opened.get("window") or "WhatsApp"
    if not opened.get("content_ready"):
        return _result(
            False,
            "WhatsApp window opened but its interface did not become readable; try again",
            contact=person,
            window=window,
            step="accessibility",
        )

    searched = await uia.click(window, "Search or start a new chat", kind=None, timeout=6.0)
    if not searched.get("ok"):
        searched = await uia.click(window, "search", kind=None, timeout=4.0)
    if not searched.get("ok"):
        return _result(
            False,
            "could not find the WhatsApp search control",
            contact=person,
            window=window,
            step="search_box",
            detail=searched.get("message"),
        )

    typed = await uia.type_text(window, person, timeout=6.0)
    if not typed.get("ok"):
        return _result(False, f"could not type the contact name: {typed.get('message')}", contact=person)

    await asyncio.sleep(1.2)
    menu_items: list[str] = []
    picked = await _pick_contact_row(window, person)
    if not picked.get("ok"):
        return _result(
            False,
            picked.get("message", "contact pick failed"),
            contact=person,
            window=window,
            step="contact_pick",
        )
    if menu_first:
        await asyncio.sleep(0.6)
        menu_loc = await uia.locate(window, "Menu", kind=None, timeout=5.0, limit=25)
        header = [
            m for m in (menu_loc.get("matches") or []) if m.get("located")
            and (m.get("rect") or {}).get("center_y", 9999) < 250
        ]
        if header:
            await uia.click(window, "Menu", kind=None, timeout=5.0)
            await asyncio.sleep(0.8)
            menu_read = await uia.read(window, 20, 3.0)
            menu_items = [str(t) for t in (menu_read.get("text") or [])][:12]
            await uia.keys(window, "{Esc}", timeout=4.0)
            await asyncio.sleep(0.5)

    await asyncio.sleep(0.8)
    composed = await uia.type_text(window, body, timeout=6.0)
    if not composed.get("ok"):
        return _result(False, f"could not type the message: {composed.get('message')}", contact=person)

    await asyncio.sleep(0.6)
    readback = await uia.read(window, 40, 4.0)
    items = readback.get("text") if isinstance(readback, dict) else None
    joined = " ".join(str(t) for t in (items or []))
    text_verified = body[:60] in joined
    if not send:
        return _result(
            True,
            f"message typed for {person} but not sent",
            contact=person,
            body=body,
            sent=False,
            text_verified=text_verified,
            window=window,
        )

    sent = await uia.keys(window, "{Enter}", timeout=6.0)
    if not sent.get("ok"):
        return _result(False, f"send failed: {sent.get('message')}", contact=person, sent=False)
    await asyncio.sleep(1.0)
    sentcheck = await uia.read(window, 60, 4.0)
    sent_items = sentcheck.get("text") if isinstance(sentcheck, dict) else None
    sent_joined = " ".join(str(t) for t in (sent_items or []))
    sent_verified = body[:60] in sent_joined
    return _result(
        True,
        f"message sent to {person}" if sent_verified else f"send attempted to {person}; delivery could not be confirmed",
        contact=person,
        body=body,
        sent=True,
        sent_verified=sent_verified,
        window=window,
    )
