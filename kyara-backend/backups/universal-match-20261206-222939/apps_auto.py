from __future__ import annotations

import asyncio
import re
import subprocess
import time
import urllib.parse
import threading
import urllib.request
from typing import Any

import uia

BROWSER_HINTS = ("chrome", "edge", "firefox", "brave", "opera")
WHATSAPP_TITLES = ("whatsapp",)
# Last verified-open chat: a fresh compose for the same contact within the TTL skips
# both the composer pre-check scan and the search (the caption check before typing
# remains mandatory, so a wrong chat can never be typed into).
_LAST_CHAT: dict[str, Any] = {"contact": "", "ts": 0.0, "window": ""}
_LAST_CHAT_TTL = 120.0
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


_VIDEO_ID = re.compile(r'"videoId":"([\w-]{11})"')
_VIDEO_TITLE = re.compile(r'"videoId":"([\w-]{11})".{0,400}?"title":\{"runs":\[\{"text":"((?:[^"\\]|\\.)*)"', re.S)
_STOP_TOKENS = {"play", "song", "video", "gaana", "gana", "on", "youtube", "the", "a", "an", "ko", "laga", "lagao", "chala", "par", "pe", "no", "ads", "ad", "without", "bina", "please", "karo", "kar", "kardo", "karde", "krdo", "dena", "do", "de", "chalu", "shuru", "bajao", "bja", "chalao", "run", "start", "open", "kholo", "pesh", "hai", "wala", "wali"}
_VERSION_BOOST = ("official", "audio", "full song", "official video", "full video")
_VERSION_PENALTY = ("lyrics", "cover", "reaction", "slowed", "reverb", "1 hour", "lofi", "remix", "instrumental", "karaoke", "status")


def _tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^\w]+", text.lower()) if t and t not in _STOP_TOKENS}


def _clean_query(title: str) -> tuple[str, bool]:
    """Strip ad-related phrases; return (clean_query, no_ads_requested)."""
    cleaned = re.sub(r"(?i)\b(?:without|no|bina)\s+ads?\b", " ", title)
    return " ".join(cleaned.split()), cleaned != " ".join(title.split())


def _resolve_candidates(title: str, limit: int = 6) -> list[dict[str, str]]:
    """Top search results as [{id, title}], relevance-ordered by token overlap."""
    url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(title)
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=12) as response:
            html = response.read().decode("utf-8", "replace")
    except Exception:
        return []
    seen: dict[str, str] = {}
    seen_titles: set[str] = set()
    for vid, raw_title in _VIDEO_TITLE.findall(html)[:40]:
        vid, clean = vid, raw_title.encode().decode("unicode_escape", "ignore") if "\\u" in raw_title else raw_title
        clean = clean.encode("utf-16", "surrogatepass").decode("utf-16", "ignore") if "\\u" in raw_title else clean
        if vid not in seen and clean and clean.lower() not in seen_titles:
            seen[vid] = clean
            seen_titles.add(clean.lower())
        if len(seen) >= limit:
            break
    if not seen:
        for vid in _VIDEO_ID.findall(html)[:limit]:
            seen.setdefault(vid, vid)
    q_tokens = _tokens(title)
    q_lower = title.lower()
    scored = []
    for vid, vtitle in seen.items():
        v_lower = vtitle.lower()
        overlap = sum(1 for t in q_tokens if t in v_lower)
        phrase = 2 if q_lower in v_lower else 0
        # Prefer canonical uploads over derivative uploads, unless the query
        # itself asked for a variant ("lyrics version", "lofi", ...).
        asked_variant = any(v in q_lower for v in _VERSION_PENALTY)
        if not asked_variant:
            if any(b in v_lower for b in _VERSION_BOOST):
                overlap += 1
            if any(p in v_lower for p in _VERSION_PENALTY):
                overlap -= 1
        scored.append({"id": vid, "title": vtitle, "score": overlap + phrase})
    scored.sort(key=lambda c: c["score"], reverse=True)
    return scored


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


def resolve_pick(title: str, delegate: bool = False) -> dict[str, Any]:
    """Pick the best video for a song request, honestly.

    Returns {ok, video_id, title, played_query} or {ok: False, ambiguous,
    candidates} when two or more results tie for relevance, so the caller can
    ask the user instead of guessing. ``delegate=True`` (user said "apne man
    se" / "your choice") plays the top-ranked match instead of asking, and
    never refuses on a low relevance score.
    """
    clean, _no_ads = _clean_query(title)
    candidates = _resolve_candidates(clean or title)
    if not candidates:
        # One retry: search-page fetches occasionally fail transiently.
        time.sleep(1.5)
        candidates = _resolve_candidates(clean or title)
    if not candidates:
        return {"ok": False, "reason": "search returned no results"}
    top = candidates[0]
    q_tokens = _tokens(title)
    majority = max(1, (len(q_tokens) + 1) // 2)
    if top["score"] < majority and not title.lower() in top["title"].lower():
        if not delegate:
            return {"ok": False, "reason": f"no result clearly matches {title!r}", "candidates": [c["title"] for c in candidates[:5]]}
    ties = [c for c in candidates[:3] if c["score"] == top["score"]]
    if len(ties) > 1 and not delegate:
        # Ask only when a tie is MISSING a query token (different subject).
        # Ties that all contain every token are the same song family; play
        # the top-ranked (most canonical) one.
        if any(not all(t in c["title"].lower() for t in q_tokens) for c in ties):
            return {
                "ok": False,
                "ambiguous": True,
                "candidates": [c["title"] for c in ties],
                "message": "multiple different videos match this song — please pick one",
            }
    return {"ok": True, "video_id": top["id"], "video_title": top["title"], "played_query": title}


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


_AD_WATCH: dict[str, Any] = {"task": None, "last": None, "started": 0.0}


def _start_ad_watch() -> bool:
    """Start the bounded Edge ad-skip watcher (single instance, daemon thread)."""
    t = _AD_WATCH.get("task")
    if t is not None and t.is_alive():
        return False
    _AD_WATCH["task"] = threading.Thread(target=_ad_watch_edge, daemon=True)
    _AD_WATCH["task"].start()
    _AD_WATCH["started"] = time.monotonic()
    return True


def _ad_watch_edge(max_seconds: float = 600.0) -> None:
    """Watch managed-Edge YouTube playback; click Skip as soon as it appears.

    Runs as a daemon thread (blocking CDP calls must not depend on the
    asyncio thread pool). Bounded (max_seconds), single-flight, and every
    skip claim is verified by the post-click ad state read inside
    ``youtube_media.skip_ad``. Transient CDP hiccups are tolerated.
    """
    from adapters import youtube_media

    deadline = time.monotonic() + max_seconds
    skips = 0
    consec_fail = 0
    polls = 0
    print("[youtube-ad-watch] watching for ads", flush=True)
    while time.monotonic() < deadline:
        try:
            st = youtube_media.state("edge")
            if not (isinstance(st, dict) and st.get("ok")):
                consec_fail += 1
                if consec_fail >= 4:
                    _AD_WATCH["last"] = {"skips": skips, "ended": "player gone"}
                    print("[youtube-ad-watch] ended: player gone", flush=True)
                    return
                time.sleep(2.0)
                continue
            consec_fail = 0
            polls += 1
            _AD_WATCH["polls"] = polls
            if st.get("ad"):
                print(f"[youtube-ad-watch] ad detected (poll {polls}, pos {st.get('position')})", flush=True)
                res = youtube_media.skip_ad(12.0, "edge")
                if res.get("ok"):
                    skips += 1
                    print(f"[youtube-ad-watch] skipped ad #{skips} (click verified, ad gone)", flush=True)
                elif res.get("message"):
                    print(f"[youtube-ad-watch] {res.get('message')}", flush=True)
            else:
                print(f"[youtube-ad-watch] poll {polls}: ok ad=False pos={st.get('position')}", flush=True)
            time.sleep(1.0)
        except Exception as exc:  # never let the watcher kill playback
            print(f"[youtube-ad-watch] watcher error: {type(exc).__name__}: {exc}", flush=True)
            time.sleep(2.0)
    _AD_WATCH["last"] = {"skips": skips, "ended": "watch window elapsed"}
    print("[youtube-ad-watch] ended: watch window elapsed", flush=True)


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
    # Default playback uses the Kyara-managed debug-enabled Edge session (CDP):
    # tab reuse without duplicates, and a bounded watcher that clicks the ad
    # Skip control as soon as it appears (even 5-10s into the ad), with the
    # post-click ad state verified before any "skipped" claim.
    if wanted in (None, "edge"):
        from adapters import managed, tabs

        att = await asyncio.to_thread(managed.attach, "edge")
        if att.get("ok"):
            nav = await asyncio.to_thread(tabs.navigate, "edge", url)
            if nav.get("ok"):
                reused = bool(nav.get("reused_same_video")) or existing is not None
                window_name = str(nav.get("title") or nav.get("message") or "")[:120]
                from adapters import youtube_media as _ym

                # Verify through CDP (the session we actually control): the
                # video element must exist and the position must advance.
                playing_ok = False
                for _ in range(10):
                    s1 = await asyncio.to_thread(_ym.state, "edge")
                    if isinstance(s1, dict) and s1.get("ok") and str(s1.get("title", "")).lower().find("youtube") >= 0:
                        await asyncio.sleep(2.2)
                        s2 = await asyncio.to_thread(_ym.state, "edge")
                        if (
                            isinstance(s2, dict)
                            and s2.get("ok")
                            and not s2.get("paused")
                            and float(s2.get("position") or 0) > float(s1.get("position") or -1)
                        ):
                            playing_ok = True
                        break
                    await asyncio.sleep(1.2)
                if playing_ok:
                    started = _start_ad_watch()
                    return _result(
                        True,
                        f"playing {title}",
                        query=title,
                        window=window_name,
                        video=video,
                        verified="cdp position advanced",
                        browser="edge (managed debug session)",
                        reused=reused,
                        same_video_reused=bool(nav.get("reused_same_video")),
                        ad_watch="already running" if not started else "started",
                    )
                return _result(
                    False,
                    "opened the watch page but playback could not be verified",
                    query=title,
                    window=window_name,
                    video=video,
                    reused=reused,
                    browser="edge (managed debug session)",
                )
        # attach/nav failed: fall through to the legacy path below.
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
    if not (ok and content):
        # Stale window state: activate once more and re-probe the tree before
        # giving up, so a cold or suspended renderer gets a second chance.
        focused = await uia.focus(window["title"], timeout=6.0)
        ok = bool(focused.get("ok"))
        content = await _nudge_accessibility(window["title"], timeout=12.0)
    return _result(
        ok,
        focused.get("message", "") if ok else "window found but focus failed",
        window=window["title"],
        content_ready=content,
    )


async def _nudge_accessibility(window_title: str, timeout: float = 8.0) -> bool:
    """Wake the WebView2 renderer accessibility tree with a harmless key, then wait for content.

    The wake key is sent ONLY when the tree is not already readable: a blind Esc closes
    an open conversation and destroys the composer this module later needs to verify.
    """
    _WA_MARKERS = (
        "search", "chats", "message", "status", "update",
        "whatsapp", "unread", "favorites", "groups", "new chat", "all",
    )
    listing = await uia.read(window_title, 40, 3.0)
    items = listing.get("text") if isinstance(listing, dict) else None
    joined0 = " ".join(str(t) for t in (items or [])).lower()
    if any(marker in joined0 for marker in _WA_MARKERS):
        return True
    try:
        await uia.keys(window_title, "{Esc}", timeout=4.0)
    except Exception:
        pass
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        listing = await uia.read(window_title, 40, 3.0)
        items = listing.get("text") if isinstance(listing, dict) else None
        joined = " ".join(str(t) for t in (items or [])).lower()
        if any(marker in joined for marker in _WA_MARKERS):
            return True
        await asyncio.sleep(0.6)
    return False


def _in_viewport(rect: dict[str, Any], win_rect: dict[str, int] | None) -> bool:
    """True when a row's center lies inside the window's visible area (with margin)."""
    if not win_rect:
        return True
    cy = rect.get("center_y")
    cx = rect.get("center_x")
    if cy is None or cx is None:
        return False
    margin = 8
    return (
        win_rect["top"] + margin <= cy <= win_rect["bottom"] - margin
        and win_rect["left"] + margin <= cx <= win_rect["right"] - margin
    )


async def _pick_contact_row(window: str, person: str) -> dict[str, Any]:
    """Click the contact's chat row. Mirror-pane duplicates of the same rect are one element.

    WebView2's virtualized chat list exposes rows scrolled out of the viewport with
    valid-looking but off-screen rectangles; clicking those silently does nothing.
    Only rows actually inside the window's viewport are considered.
    """
    located = await uia.locate(window, person, kind=None, timeout=6.0, limit=25)
    matches = [m for m in (located.get("matches") or []) if m.get("located")]
    win_rect = await uia.window_rect(window)
    rows = [
        m
        for m in matches
        if ("dataitem" in str(m.get("type", "")).lower() or "listitem" in str(m.get("type", "")).lower())
        and _in_viewport(m.get("rect") or {}, win_rect)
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
        seen_names = [str(m.get("name", ""))[:24] for m in matches if m.get("name")][:5]
        hint = f"; closest rows seen: {', '.join(seen_names)}" if seen_names else ""
        return _result(
            False,
            f"no conversation matching {person!r} was found; ask the user to confirm the contact{hint}",
            status="not_found",
            seen=[str(m.get('type')) for m in matches][:8],
        )
    if len(unique) > 1:
        names = [str(u.get("name", ""))[:28] for u in unique][:5]
        return _result(
            False,
            f"{len(unique)} different chats match {person!r} ({', '.join(names)}); ask the user which one before sending",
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


async def whatsapp_search(query: str, open_chat: bool = False) -> dict[str, Any]:
    """Search WhatsApp for a contact/group and report the visible matching names.

    Never types a message and never sends. With open_chat=True it additionally opens
    the single verified match (asking instead when several different chats match).
    The current conversation is closed first either way, so the active chat is never
    silently used as the target.
    """
    term = (query or "").strip()
    if not term:
        return _result(False, "a contact or group name to search for is required", status="no_query")
    opened = await whatsapp_open()
    if not opened.get("ok"):
        return _result(False, opened.get("message", "WhatsApp unavailable"), step="open", query=term)
    window = opened.get("window") or "WhatsApp"
    if not opened.get("content_ready"):
        return _result(False, "WhatsApp interface not readable", step="accessibility", query=term)

    if not open_chat:
        found = await uia.search_read(window, term)
        if not found.get("ok"):
            await _nudge_accessibility(window, timeout=10.0)
            found = await uia.search_read(window, term)
        return _result(
            bool(found.get("ok")),
            found.get("message", f"search for {term!r} failed"),
            query=term,
            status=found.get("status"),
            candidates=found.get("candidates") or [],
            opened=False,
        )

    picked = await uia.search_pick(window, term)
    if not picked.get("ok"):
        await _nudge_accessibility(window, timeout=10.0)
        picked = await uia.search_pick(window, term)
    if not picked.get("ok"):
        status = picked.get("status")
        return _result(
            False,
            picked.get("message", f"no WhatsApp chats matched {term!r}"),
            step="contact_pick",
            query=term,
            status=status if status in ("ambiguous", "no_results") else "search_failed",
            candidates=picked.get("candidates") or [],
        )
    return _result(
        True,
        f"opened the verified chat for {term!r}; ready for a message",
        query=term,
        candidates=picked.get("candidates") or [],
        opened=True,
        composer_verified=bool(picked.get("composer_verified")),
        row=picked.get("row"),
    )


async def whatsapp_compose(    contact: str,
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

    # Composer-first shortcut: if a chat is already open and its composer names this
    # contact ("Type a message to <person>"), skip the search entirely — searching from
    # an open chat lists messages-in-chat, not chat rows, and can end in the wrong chat.
    _t0 = time.monotonic()
    _timing: dict[str, float] = {}
    cached = (
        _LAST_CHAT["contact"] == person.lower()
        and window == _LAST_CHAT["window"]
        and time.monotonic() - _LAST_CHAT["ts"] < _LAST_CHAT_TTL
    )
    pre_hits: list[dict[str, Any]] = []
    pre_name = ""
    if cached:
        # Fresh proof this exact chat was open moments ago; the mandatory caption
        # check before typing still gates correctness.
        pre_name = f"Type a message to {person}"
    else:
        pre = await uia.locate(window, "Type a message", kind=None, timeout=4.0, limit=1)
        pre_hits = [
            m for m in (pre.get("matches") or [])
            if m.get("located") and _in_viewport(m.get("rect") or {}, await uia.window_rect(window))
        ]
        pre_name = str((pre_hits[0] or {}).get("name", "")) if pre_hits else ""
    _timing["precheck_ms"] = int((time.monotonic() - _t0) * 1000)
    if not (pre_hits and person.lower()[:6] in pre_name.lower()) and not cached:
        # Search+pick must run as ONE real-input sequence: WebView2 closes the search
        # overlay when focus shifts between separate calls, and drops UIA-typed text.
        _tsp = time.monotonic()
        picked = await uia.search_pick(window, person)
        if not picked.get("ok"):
            # Cold WebView2 tree: wake accessibility once and retry.
            await _nudge_accessibility(window, timeout=10.0)
            picked = await uia.search_pick(window, person)
        _timing["search_pick_ms"] = int((time.monotonic() - _tsp) * 1000)
        if not picked.get("ok"):
            return _result(
                False,
                picked.get("message", "contact pick failed"),
                contact=person,
                window=window,
                step="contact_pick",
                picked_status=picked.get("status"),
                candidates=picked.get("candidates") or [],
                matches=picked.get("matches"),
            )
    # Verify the conversation that actually opened before typing anything.
    # NOTE: no Esc here — WhatsApp closes the search overlay itself when a chat opens,
    # and an Esc at this point closes the fresh conversation instead of just the overlay.
    # The header lookup is y-banded (top strip) so the tree walk stops at the first
    # header hit instead of scanning the whole WebView2 tree.
    await asyncio.sleep(0.3)
    header_hits: list[dict[str, Any]] = []
    wr_top = (await uia.window_rect(window)).get("top", 0)
    for _attempt in range(3):
        header_loc = await uia.locate(
            window, person, kind=None, timeout=5.0, limit=15, y_min=wr_top - 20, y_max=wr_top + 180
        )
        header_hits = [m for m in (header_loc.get("matches") or []) if m.get("located")]
        if header_hits:
            break
        await asyncio.sleep(1.2)
    if not header_hits:
        # Enter-style opens can land on the Contact info panel instead of the chat;
        # Esc recovers to the chat and a second header check decides.
        info_loc = await uia.locate(window, f"Contact info", kind=None, timeout=3.0, limit=4)
        if any(m.get("located") for m in (info_loc.get("matches") or [])):
            await uia.keys(window, "{Esc}", timeout=4.0)
            await asyncio.sleep(1.0)
            header_loc = await uia.locate(
                window, person, kind=None, timeout=5.0, limit=15, y_min=wr_top - 20, y_max=wr_top + 180
            )
            header_hits = [m for m in (header_loc.get("matches") or []) if m.get("located")]
    if not header_hits:
        # A composer already naming this contact is itself proof the right chat is open
        # (its caption is "Type a message to <person>"): the header text can be missing
        # from the UIA tree while the chat is fine. Only fail when BOTH are absent.
        comp2 = await uia.locate(window, "Type a message", kind=None, timeout=4.0, limit=1)
        comp2_hits = [
            m for m in (comp2.get("matches") or [])
            if m.get("located") and _in_viewport(m.get("rect") or {}, await uia.window_rect(window))
        ]
        comp2_name = str((comp2_hits[0] or {}).get("name", "")) if comp2_hits else ""
        if not (comp2_hits and person.lower()[:6] in comp2_name.lower()):
            _LAST_CHAT.update({"contact": "", "ts": 0.0, "window": ""})
            shown = comp2_name.strip()
            extra = f" (the open chat is {shown.split('to ', 1)[-1]!r})" if shown and "to " in shown.lower() else ""
            return _result(
                False,
                f"the opened chat could not be verified as {person!r}{extra}; nothing was typed or sent",
                contact=person,
                window=window,
                step="chat_header_verify",
            )
    # The composer must be present. Identity is already anchored: this line is only
    # reachable when the y-banded conversation header named the contact, or the
    # composer-naming fallback passed. The composer caption is NOT an identity
    # signal — for business chats it reads "Type a message to +91 8xxxx" (phone
    # number), never the display name — so accept the standard placeholder too.
    comp_loc = await uia.locate(window, "Type a message", kind=None, timeout=5.0, limit=1)
    comp_hits = [
        m for m in (comp_loc.get("matches") or [])
        if m.get("located") and _in_viewport(m.get("rect") or {}, await uia.window_rect(window))
    ]
    comp_name = str((comp_hits[0] or {}).get("name", "")) if comp_hits else ""
    if not comp_hits:
        # Some chats (notably groups and heavy threads) virtualize the composer out
        # of the UIA tree until it takes focus. Identity is already verified by the
        # header, so focusing the composer REGION (bottom strip of the chat area)
        # is safe: it summons the control without typing anything.
        wr2 = await uia.window_rect(window)
        if wr2.get("width") and wr2.get("height"):
            from pcwin.input import mouse_click as _mc

            _mc(int(wr2["left"]) + int(wr2["width"]) // 2,
                int(wr2["top"]) + int(wr2["height"]) - 60)
            await asyncio.sleep(1.0)
            comp_loc = await uia.locate(window, "Type a message", kind=None, timeout=4.0, limit=1)
            comp_hits = [
                m for m in (comp_loc.get("matches") or [])
                if m.get("located") and _in_viewport(m.get("rect") or {}, await uia.window_rect(window))
            ]
            comp_name = str((comp_hits[0] or {}).get("name", "")) if comp_hits else ""
    composer_ok = bool(comp_hits) and (
        person.lower()[:6] in comp_name.lower()
        or comp_name.lower().startswith("type a message")
        or comp_name == ""
    )
    if not composer_ok:
        _LAST_CHAT.update({"contact": "", "ts": 0.0, "window": ""})
        return _result(
            False,
            f"the message composer for {person!r} could not be verified; nothing was typed or sent",
            contact=person,
            window=window,
            step="composer_verify",
            composer=comp_name[:60],
        )
    _timing["verify_chat_ms"] = int((time.monotonic() - _t0) * 1000)
    _LAST_CHAT.update({"contact": person.lower(), "ts": time.monotonic(), "window": window})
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

    await asyncio.sleep(0.3)
    # Focus the composer, then paste the message (WebView2 drops UIA-typed text; the
    # clipboard path is exact for emoji/Unicode and needs no key synthesis).
    if not await uia.click(window, comp_name or "Type a message", kind=None, timeout=5.0):
        pass  # click best-effort; the paste verifies success, not the click
    await uia.set_clipboard(body)
    pasted = await uia.real_press(window, "ctrl+v", timeout=5.0)
    if not pasted.get("ok"):
        return _result(False, f"could not paste the message: {pasted.get('message')}", contact=person)

    await asyncio.sleep(0.5)
    # Verify the paste by reading the COMPOSER's own value (ValuePattern), never by
    # matching window-wide text: an identical older message in the conversation must
    # not pass for this one, and an untargeted paste must fail loudly.
    value_info = await uia.composer_value(window, 4.0)
    comp_value = value_info.get("value") if value_info.get("ok") else None
    if comp_value is not None:
        text_verified = comp_value.strip() == body or comp_value.strip().endswith(body)
        if not text_verified:
            return _result(
                False,
                f"the message did not land in the composer; nothing was sent to {person}",
                contact=person,
                body=body,
                sent=False,
                step="compose_verify",
            )
    else:
        # Composer value unreadable: fall back to window text, but keep the weak
        # signal visible in the result.
        readback = await uia.read(window, 40, 4.0)
        items = readback.get("text") if isinstance(readback, dict) else None
        joined = " ".join(str(t) for t in (items or []))
        text_verified = body[:60] in joined
    _timing["type_paste_ms"] = int((time.monotonic() - _t0) * 1000)
    _timing["verify_text_ms"] = int((time.monotonic() - _t0) * 1000)
    if not send:
        return _result(
            True,
            f"message typed for {person} but not sent",
            contact=person,
            body=body,
            sent=False,
            text_verified=text_verified,
            window=window,
            _timing=_timing,
        )
    if not text_verified:
        # The exact text could not be confirmed in the composer: never send blind.
        return _result(
            False,
            f"the typed message could not be verified in the composer; nothing was sent to {person}",
            contact=person,
            body=body,
            sent=False,
            text_verified=False,
            window=window,
            step="compose_verify",
        )

    sent = await uia.keys(window, "{Enter}", timeout=6.0)
    if not sent.get("ok"):
        return _result(False, f"send failed: {sent.get('message')}", contact=person, sent=False)
    # The composer must be EMPTY again — direct evidence the message left. Window
    # text can still show the same words from older messages, so it never decides.
    sent_verified = False
    retried_once = False
    for _sv in range(3):
        await asyncio.sleep(0.8)
        after = await uia.composer_value(window, 3.0)
        if not after.get("ok"):
            break
        if not str(after.get("value") or "").strip():
            sent_verified = True
            break
        if not retried_once:
            # One safe retry: the text is already sitting in the composer, so
            # pressing Enter again cannot duplicate it. Never re-type or re-paste.
            retried_once = True
            await uia.keys(window, "{Enter}", timeout=6.0)
    _timing["send_verify_ms"] = int((time.monotonic() - _t0) * 1000)
    if not sent_verified:
        final = await uia.composer_value(window, 3.0)
        if final.get("ok") and str(final.get("value") or "").strip():
            return _result(
                False,
                f"the send action did not complete — the message is still in the composer and was NOT sent to {person}",
                contact=person,
                body=body,
                sent=False,
                uncertain=False,
                step="send_verify",
            )
        return _result(
            False,
            f"send to {person} could not be verified — treat it as UNVERIFIED, not as delivered",
            contact=person,
            body=body,
            sent=False,
            uncertain=True,
            step="send_verify",
        )
    # Best-effort extra proof: the outgoing text visible as a message bubble in the
    # conversation area. Informational only — identical older messages make the
    # readback unreliable, which is why the composer state decides.
    try:
        comp_loc = await uia.locate(window, "Type a message", None, 3.0, 1)
        comp_y = ((comp_loc.get("matches") or [{}])[0].get("rect") or {}).get("center_y")
        bubble_loc = await uia.locate(window, body[:24], None, 3.0, 3)
        bubble_seen = any(
            m.get("located")
            and (comp_y is None or ((m.get("rect") or {}).get("center_y") or 10**9) < comp_y)
            for m in (bubble_loc.get("matches") or [])
        )
    except Exception:
        bubble_seen = False
    return _result(
        True,
        f"message sent to {person}" + (" and visible in the conversation" if bubble_seen else ""),
        contact=person,
        body=body,
        sent=True,
        bubble_seen=bubble_seen,
        sent_verified=sent_verified,
        window=window,
        _timing=_timing,
    )
