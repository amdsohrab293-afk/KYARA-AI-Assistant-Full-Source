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
    if window is not None:
        focused = await uia.focus(window["title"], timeout=5.0)
        return _result(bool(focused.get("ok")), focused.get("message", ""), window=window["title"])
    try:
        subprocess.Popen(["cmd", "/c", "start", "", "whatsapp://"], shell=False)
    except OSError as exc:
        return _result(False, f"could not launch WhatsApp: {exc}")
    window = await _find_window(WHATSAPP_TITLES, timeout)
    if window is None:
        return _result(False, "WhatsApp did not open; install WhatsApp Desktop or use WhatsApp Web")
    focused = await uia.focus(window["title"], timeout=6.0)
    return _result(bool(focused.get("ok")), focused.get("message", ""), window=window["title"])


async def whatsapp_compose(contact: str, message: str, send: bool = False) -> dict[str, Any]:
    """Open a contact chat and type a message. Sending requires send=True."""
    person = (contact or "").strip()
    body = (message or "").strip()
    if not person:
        return _result(False, "a contact name is required")
    if not body:
        return _result(False, "a message body is required")

    opened = await whatsapp_open()
    if not opened.get("ok"):
        return _result(False, opened.get("message", "WhatsApp unavailable"), contact=person)
    window = opened.get("window") or "WhatsApp"

    searched = await uia.click(window, "search", kind=None, timeout=6.0)
    if not searched.get("ok"):
        return _result(False, "could not find the WhatsApp search box", contact=person, window=window)

    typed = await uia.type_text(window, person, timeout=6.0)
    if not typed.get("ok"):
        return _result(False, f"could not type the contact name: {typed.get('message')}", contact=person)

    await asyncio.sleep(1.2)
    picked = await uia.click(window, person, kind="ListItem", timeout=6.0)
    if not picked.get("ok"):
        return _result(
            False,
            f"no conversation matching {person!r} was found; ask the user to confirm the contact",
            contact=person,
            window=window,
        )

    await asyncio.sleep(0.8)
    composed = await uia.type_text(window, body, timeout=6.0)
    if not composed.get("ok"):
        return _result(False, f"could not type the message: {composed.get('message')}", contact=person)

    if not send:
        return _result(
            True,
            f"message typed for {person} but not sent",
            contact=person,
            body=body,
            sent=False,
            window=window,
        )

    sent = await uia.keys(window, "{Enter}", timeout=6.0)
    if not sent.get("ok"):
        return _result(False, f"send failed: {sent.get('message')}", contact=person, sent=False)
    await asyncio.sleep(1.0)
    return _result(True, f"message sent to {person}", contact=person, body=body, sent=True, window=window)
