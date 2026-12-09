from __future__ import annotations

import time
from typing import Any

from . import browser, cdp

WEB_URL = "https://web.whatsapp.com"

_STATUS_JS = """
(() => {
  const qr = document.querySelector('canvas[aria-label*="QR"], [data-ref] canvas, canvas');
  const pane = document.querySelector('#pane-side, [aria-label="Chat list"], [aria-label*="Chat list"]');
  const header = document.querySelector('header');
  return {
    title: document.title,
    qr: !!qr && !pane,
    logged_in: !!pane,
    has_header: !!header,
  };
})()
"""

_SEARCH_JS = """
(() => {
  const box = document.querySelector('div[contenteditable="true"][data-tab="3"]')
    || document.querySelector('#side div[contenteditable="true"]')
    || document.querySelector('div[contenteditable="true"][role="textbox"]');
  if (!box) return {ok: false, reason: 'search box not found'};
  box.focus();
  return {ok: true};
})()
"""

_TYPE_JS = """
(() => {
  const box = document.querySelector('div[contenteditable="true"][data-tab="3"]')
    || document.querySelector('#side div[contenteditable="true"]')
    || document.querySelector('div[contenteditable="true"][role="textbox"]');
  if (!box) return {ok: false, reason: 'search box not found'};
  box.focus();
  document.execCommand('selectAll', false, null);
  document.execCommand('insertText', false, %s);
  return {ok: true, value: box.innerText};
})()
"""

_RESULTS_JS = """
(() => {
  const rows = Array.from(document.querySelectorAll('#pane-side [role="listitem"], #pane-side div[role="row"], #pane-side div[tabindex="-1"]'));
  const names = [];
  for (const row of rows) {
    const span = row.querySelector('span[title]');
    const name = span ? span.getAttribute('title') : (row.innerText || '').split('\\n')[0];
    if (name) names.push({name: name.trim(), index: names.length});
  }
  return names.slice(0, 25);
})()
"""

_CLICK_RESULT_JS = """
(() => {
  const rows = Array.from(document.querySelectorAll('#pane-side [role="listitem"], #pane-side div[role="row"], #pane-side div[tabindex="-1"]'));
  const want = %s;
  for (const row of rows) {
    const span = row.querySelector('span[title]');
    const name = span ? span.getAttribute('title') : (row.innerText || '').split('\\n')[0];
    if (!name) continue;
    if (name.trim().toLowerCase() === want) {
      row.click();
      return {clicked: true, name: name.trim()};
    }
  }
  return {clicked: false};
})()
"""

_HEADER_JS = """
(() => {
  const header = document.querySelector('header');
  if (!header) return {ok: false};
  const span = header.querySelector('span[title]');
  return {ok: true, title: span ? span.getAttribute('title') : (header.innerText || '').split('\\n')[0]};
})()
"""

_COMPOSE_JS = """
(() => {
  const box = document.querySelector('footer div[contenteditable="true"]')
    || document.querySelector('div[contenteditable="true"][data-tab="10"]')
    || document.querySelector('div[contenteditable="true"][role="textbox"]:not([data-tab="3"])');
  if (!box) return {ok: false, reason: 'message box not found'};
  box.focus();
  document.execCommand('insertText', false, %s);
  return {ok: true, value: (box.innerText || '').trim()};
})()
"""

_SEND_JS = """
(() => {
  const button = document.querySelector('button[aria-label="Send"], span[data-icon="send"]');
  if (button) {
    const target = button.closest('button') || button;
    target.click();
    return {ok: true, via: 'button'};
  }
  const box = document.querySelector('footer div[contenteditable="true"]');
  if (!box) return {ok: false, reason: 'no message box'};
  box.focus();
  box.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true}));
  return {ok: true, via: 'enter'};
})()
"""

_LAST_OUT_JS = """
(() => {
  const out = document.querySelectorAll('.message-out, div[class*="message-out"]');
  if (!out.length) return {ok: false, count: 0};
  const last = out[out.length - 1];
  return {ok: true, count: out.length, text: (last.innerText || '').trim().slice(0, 200)};
})()
"""


def _session() -> cdp.Session:
    return cdp.open_session("whatsapp")


def status() -> dict[str, Any]:
    try:
        with _session() as session:
            data = session.eval(_STATUS_JS)
    except cdp.CDPError as exc:
        return {"ok": False, "logged_in": False, "message": str(exc)}
    if not isinstance(data, dict):
        return {"ok": False, "logged_in": False, "message": "unexpected page state"}
    return {
        "ok": bool(data.get("logged_in")),
        "logged_in": bool(data.get("logged_in")),
        "qr": bool(data.get("qr")),
        "message": (
            "WhatsApp Web is paired"
            if data.get("logged_in")
            else "WhatsApp Web is showing a QR code; scan it once in the browser to pair"
        ),
    }


def open_web() -> dict[str, Any]:
    ready = browser.ensure_debug("chrome", url=WEB_URL)
    if not ready.get("ok"):
        return {"ok": False, "message": ready.get("message", "could not start Chrome")}
    deadline = time.monotonic() + 25.0
    while time.monotonic() < deadline:
        if cdp.find_page("whatsapp") is None:
            try:
                with cdp.open_session("youtube") as session:
                    session.call("Target.createTarget", {"url": WEB_URL})
            except cdp.CDPError:
                pass
            time.sleep(2.0)
            continue
        state = status()
        if state.get("logged_in"):
            return {"ok": True, "message": "WhatsApp Web ready", "mode": "web"}
        if state.get("qr"):
            return {
                "ok": False,
                "message": "WhatsApp Web needs pairing: scan the QR code shown in the browser once",
                "mode": "web",
                "needs_pairing": True,
            }
        time.sleep(1.5)
    return {"ok": False, "message": "WhatsApp Web did not finish loading", "mode": "web"}


def select_contact(name: str) -> dict[str, Any]:
    person = (name or "").strip()
    if not person:
        return {"ok": False, "message": "a contact name is required"}
    try:
        with _session() as session:
            focused = session.eval(_SEARCH_JS)
            if not isinstance(focused, dict) or not focused.get("ok"):
                return {"ok": False, "message": "could not find the WhatsApp search box"}
            typed = session.eval(_TYPE_JS % repr(person))
            if not isinstance(typed, dict) or not typed.get("ok"):
                return {"ok": False, "message": "could not type into the search box"}
            time.sleep(1.6)
            results = session.eval(_RESULTS_JS)
            names = [r.get("name") for r in results] if isinstance(results, list) else []
            clicked = session.eval(_CLICK_RESULT_JS % repr(person.lower()))
            if not isinstance(clicked, dict) or not clicked.get("clicked"):
                return {
                    "ok": False,
                    "message": f"no conversation named exactly {person!r}; saw {names[:6]}",
                    "candidates": names[:6],
                }
            time.sleep(1.4)
            header = session.eval(_HEADER_JS)
    except cdp.CDPError as exc:
        return {"ok": False, "message": str(exc)}
    title = str((header or {}).get("title") or "").strip()
    if title.lower() != person.lower():
        return {
            "ok": False,
            "message": f"opened conversation header {title!r} which does not match {person!r}",
            "header": title,
        }
    return {"ok": True, "message": f"conversation with {title} is open", "contact": title}


def compose(message: str) -> dict[str, Any]:
    body = (message or "").strip()
    if not body:
        return {"ok": False, "message": "a message body is required"}
    try:
        with _session() as session:
            typed = session.eval(_COMPOSE_JS % repr(body))
    except cdp.CDPError as exc:
        return {"ok": False, "message": str(exc)}
    if not isinstance(typed, dict) or not typed.get("ok"):
        return {"ok": False, "message": "could not find the message box"}
    value = str(typed.get("value") or "")
    if value.strip() != body:
        return {
            "ok": False,
            "message": f"typed text does not match the requested message ({value[:60]!r})",
            "typed": value[:120],
        }
    return {"ok": True, "message": "message typed and verified in the box", "body": body}


def send() -> dict[str, Any]:
    try:
        with _session() as session:
            before = session.eval(_LAST_OUT_JS)
            count_before = int((before or {}).get("count") or 0)
            sent = session.eval(_SEND_JS)
            if not isinstance(sent, dict) or not sent.get("ok"):
                return {"ok": False, "message": "could not trigger send"}
            time.sleep(2.0)
            after = session.eval(_LAST_OUT_JS)
    except cdp.CDPError as exc:
        return {"ok": False, "message": str(exc)}
    count_after = int((after or {}).get("count") or 0)
    text = str((after or {}).get("text") or "")
    if count_after <= count_before:
        return {
            "ok": False,
            "message": "no new outgoing message appeared after sending",
            "count_before": count_before,
            "count_after": count_after,
        }
    return {
        "ok": True,
        "message": f"message sent and visible in the conversation ({text[:60]!r})",
        "count_before": count_before,
        "count_after": count_after,
        "text": text,
    }
