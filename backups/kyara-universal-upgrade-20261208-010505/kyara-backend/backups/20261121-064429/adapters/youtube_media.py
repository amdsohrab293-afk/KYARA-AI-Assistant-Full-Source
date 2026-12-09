from __future__ import annotations

import time
from typing import Any

from . import cdp, managed

SKIP_SELECTORS = (
    ".ytp-skip-ad-button",
    ".ytp-ad-skip-button",
    ".ytp-ad-skip-button-modern",
    "button.ytp-ad-skip-button-container",
    ".ytp-ad-skip-button-slot button",
)

_STATE_JS = """
(() => {
  const v = document.querySelector('video');
  if (!v) return {ok: false, reason: 'no video element'};
  const ad = document.querySelector('.ad-showing, .ytp-ad-player-overlay');
  return {
    ok: true,
    position: Math.round(v.currentTime * 10) / 10,
    duration: Math.round((v.duration || 0) * 10) / 10,
    paused: !!v.paused,
    muted: !!v.muted,
    volume: Math.round(v.volume * 100),
    ad: !!ad,
    title: document.title,
  };
})()
"""

_SKIP_JS = """
(() => {
  const selectors = %s;
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return r.width > 4 && r.height > 4 && style.visibility !== 'hidden' && style.display !== 'none' && Number(style.opacity || 1) > 0.05;
  };
  for (const sel of selectors) {
    const el = document.querySelector(sel);
    if (visible(el)) {
      el.click();
      return {clicked: true, selector: sel, label: (el.textContent || '').trim().slice(0, 40)};
    }
  }
  const ad = document.querySelector('.ad-showing, .ytp-ad-player-overlay');
  return {clicked: false, ad: !!ad, reason: ad ? 'ad playing but no visible skip control' : 'no ad'};
})()
""" % (list(SKIP_SELECTORS),)


def _session(browser: str = "chrome") -> cdp.Session:
    """Open a page session on the managed instance of ``browser``."""
    name = managed.browser_adapter.normalise(browser) or "chrome"
    port = managed.PORTS.get(name)
    if port is None:
        raise cdp.CDPError(f"unknown browser {browser!r}")
    return cdp.open_session("youtube", port)


def state(browser: str = "chrome") -> dict[str, Any]:
    try:
        with _session(browser) as session:
            data = session.eval(_STATE_JS)
    except cdp.CDPError as exc:
        return {"ok": False, "message": str(exc)}
    if not isinstance(data, dict) or not data.get("ok"):
        return {"ok": False, "message": (data or {}).get("reason", "no player")}
    return data


def skip_ad(timeout: float = 8.0, browser: str = "chrome") -> dict[str, Any]:
    """Click a visible Skip Ads control; report honestly when none is available."""
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        try:
            with _session(browser) as session:
                before = session.eval(_STATE_JS)
                if not isinstance(before, dict) or not before.get("ok"):
                    return {"ok": False, "message": "no player found"}
                if not before.get("ad"):
                    return {
                        "ok": False,
                        "message": "no ad is playing, so there is nothing to skip",
                        "ad": False,
                    }
                clicked = session.eval(_SKIP_JS)
                last = clicked if isinstance(clicked, dict) else {}
                if last.get("clicked"):
                    time.sleep(1.2)
                    after = session.eval(_STATE_JS)
                    still_ad = bool((after or {}).get("ad"))
                    return {
                        "ok": not still_ad,
                        "message": (
                            f"clicked {last.get('label') or last.get('selector')} and the ad ended"
                            if not still_ad
                            else "clicked skip but an ad is still showing"
                        ),
                        "selector": last.get("selector"),
                        "ad_after": still_ad,
                    }
        except cdp.CDPError as exc:
            return {"ok": False, "message": str(exc)}
        time.sleep(0.8)
    return {
        "ok": False,
        "message": (
            f"no skippable ad control appeared within {timeout:.0f}s"
            + (f" ({last.get('reason')})" if last.get("reason") else "")
        ),
        "ad": True,
        "tested": False,
    }


def seek(seconds: float, browser: str = "chrome") -> dict[str, Any]:
    """Move playback by ``seconds`` and verify the position actually changed."""
    try:
        with _session(browser) as session:
            before = session.eval(_STATE_JS)
            if not isinstance(before, dict) or not before.get("ok"):
                return {"ok": False, "message": "no player found"}
            start = float(before.get("position") or 0)
            duration = float(before.get("duration") or 0)
            target = max(0.0, start + seconds)
            if duration:
                target = min(target, max(0.0, duration - 0.5))
            session.eval(
                "(() => { const v = document.querySelector('video');"
                f" v.currentTime = {target}; return v.currentTime; }})()"
            )
            time.sleep(0.6)
            after = session.eval(_STATE_JS)
    except cdp.CDPError as exc:
        return {"ok": False, "message": str(exc)}
    end = float((after or {}).get("position") or 0)
    moved = abs(end - start) >= max(1.0, abs(seconds) * 0.5)
    return {
        "ok": moved,
        "message": (
            f"moved {start:.1f}s to {end:.1f}s"
            if moved
            else f"position did not change (still {end:.1f}s)"
        ),
        "from": start,
        "to": end,
        "requested": seconds,
    }


def _toggle(expression: str, expect: str, label: str, browser: str = "chrome") -> dict[str, Any]:
    try:
        with _session(browser) as session:
            before = session.eval(_STATE_JS)
            if not isinstance(before, dict) or not before.get("ok"):
                return {"ok": False, "message": "no player found"}
            session.eval(expression)
            time.sleep(0.5)
            after = session.eval(_STATE_JS)
    except cdp.CDPError as exc:
        return {"ok": False, "message": str(exc)}
    value = (after or {}).get(expect)
    return {"ok": bool(value), "message": f"{label}: {expect}={value}", expect: value}


def pause(browser: str = "chrome") -> dict[str, Any]:
    return _toggle(
        "(() => { const v=document.querySelector('video'); v.pause(); return v.paused; })()",
        "paused",
        "paused",
        browser,
    )


def resume(browser: str = "chrome") -> dict[str, Any]:
    try:
        with _session(browser) as session:
            session.eval(
                "(() => { const v=document.querySelector('video');"
                " const p=v.play(); if(p&&p.catch) p.catch(()=>{}); return true; })()",
                user_gesture=True,
            )
            time.sleep(1.2)
            after = session.eval(_STATE_JS)
    except cdp.CDPError as exc:
        return {"ok": False, "message": str(exc)}
    paused = bool((after or {}).get("paused"))
    return {"ok": not paused, "message": f"playing: paused={paused}", "paused": paused}


def mute(browser: str = "chrome") -> dict[str, Any]:
    return _toggle(
        "(() => { const v=document.querySelector('video'); v.muted=true; return v.muted; })()",
        "muted",
        "muted",
        browser,
    )


def unmute(browser: str = "chrome") -> dict[str, Any]:
    try:
        with _session(browser) as session:
            session.eval(
                "(() => { const v=document.querySelector('video'); v.muted=false; return v.muted; })()"
            )
            time.sleep(0.4)
            after = session.eval(_STATE_JS)
    except cdp.CDPError as exc:
        return {"ok": False, "message": str(exc)}
    muted = bool((after or {}).get("muted"))
    return {"ok": not muted, "message": f"unmuted: muted={muted}", "muted": muted}


def volume(percent: int, browser: str = "chrome") -> dict[str, Any]:
    level = max(0, min(100, int(percent)))
    try:
        with _session(browser) as session:
            session.eval(
                "(() => { const v=document.querySelector('video');"
                f" v.volume = {level / 100.0}; v.muted = false; return v.volume; }})()"
            )
            time.sleep(0.4)
            after = session.eval(_STATE_JS)
    except cdp.CDPError as exc:
        return {"ok": False, "message": str(exc)}
    got = int((after or {}).get("volume") or 0)
    return {
        "ok": abs(got - level) <= 2,
        "message": f"player volume {got}%",
        "volume": got,
        "requested": level,
    }
