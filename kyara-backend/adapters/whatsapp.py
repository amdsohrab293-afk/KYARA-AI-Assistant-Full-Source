from __future__ import annotations

import time
from typing import Any

from . import browser, cdp
import entity_match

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
  const rows = Array.from(document.querySelectorAll('#pane-side [role="listitem"], #pane-side div[role="row"], #pane-side div[tabindex="-1"], #pane-side [data-testid="cell-frame-container"]'));
  const names = [];
  for (const row of rows) {
    // Try multiple selectors for the contact/chat name
    let name = '';
    const span = row.querySelector('span[title]');
    if (span) {
      name = span.getAttribute('title');
    } else {
      // Fallback: get first line of visible text, but exclude message preview indicators
      const text = (row.innerText || '').trim();
      const lines = text.split('\\n');
      // First line is usually the contact/chat name
      name = lines[0] || '';
    }
    if (name) {
      // Also capture the full row text for better matching
      names.push({name: name.trim(), fullText: text.trim(), index: names.length});
    }
  }
  return names.slice(0, 30);
})()
"""

_CLICK_RESULT_JS = """
(() => {
  const rows = Array.from(document.querySelectorAll('#pane-side [role="listitem"], #pane-side div[role="row"], #pane-side div[tabindex="-1"], #pane-side [data-testid="cell-frame-container"]'));
  const want = %s;
  const wantLower = want.toLowerCase();
  for (const row of rows) {
    const span = row.querySelector('span[title]');
    const name = span ? span.getAttribute('title') : (row.innerText || '').split('\\n')[0];
    if (!name) continue;
    // Use entity_match-style comparison: case-insensitive, normalized
    const normalizedName = name.trim().toLowerCase().replace(/\\s+/g, ' ');
    const normalizedWant = wantLower.replace(/\\s+/g, ' ');
    if (normalizedName === normalizedWant || normalizedName.includes(normalizedWant) || normalizedWant.includes(normalizedName)) {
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
            if not isinstance(results, list):
                return {"ok": False, "message": "unexpected search results format", "candidates": []}
            
            # Extract candidate names with full text for entity matching
            candidates = []
            for r in results:
                if isinstance(r, dict):
                    name_val = r.get("name", "").strip()
                    full_text = r.get("fullText", "").strip()
                    if name_val:
                        candidates.append({"name": name_val, "fullText": full_text})
            
            if not candidates:
                return {"ok": False, "message": f"no conversations found for {person!r}", "candidates": []}
            
            # Use entity_match for intelligent fuzzy matching
            candidate_names = [c["name"] for c in candidates]
            match_result = entity_match.resolve_entity(person, candidate_names, domain="whatsapp")
            
            if match_result.confidence == "LOW" or match_result.best is None:
                cand_names = [c["name"] for c in candidates[:6]]
                return {
                    "ok": False,
                    "message": f"no WhatsApp chat matched {person!r} with sufficient confidence",
                    "candidates": cand_names,
                    "match_confidence": "LOW",
                    "match_reason": match_result.reason,
                }
            
            if match_result.confidence == "MEDIUM" and match_result.ambiguous:
                cand_names = [c["name"] for c in candidates[:6]]
                return {
                    "ok": False,
                    "message": f"multiple contacts matched {person!r}: {', '.join(cand_names)}. Please tell me which one to use.",
                    "candidates": cand_names,
                    "match_confidence": "MEDIUM",
                    "match_reason": match_result.reason,
                }
            
            # HIGH confidence or MEDIUM with single candidate - proceed with the matched contact
            matched_name = match_result.best.label
            clicked = session.eval(_CLICK_RESULT_JS % repr(matched_name.lower()))
            if not isinstance(clicked, dict) or not clicked.get("clicked"):
                return {
                    "ok": False,
                    "message": f"could not click on matched contact {matched_name!r}",
                    "candidates": candidate_names[:6],
                    "matched": matched_name,
                }
            time.sleep(1.4)
            header = session.eval(_HEADER_JS)
    except cdp.CDPError as exc:
        return {"ok": False, "message": str(exc)}
    title = str((header or {}).get("title") or "").strip()
    # Verify with entity_match again for header
    header_match = entity_match.resolve_entity(matched_name, [title], domain="whatsapp_header")
    if header_match.confidence == "LOW" or (header_match.best and header_match.best.label.lower() != matched_name.lower()):
        return {
            "ok": False,
            "message": f"opened conversation header {title!r} which does not match {matched_name!r}",
            "header": title,
            "expected": matched_name,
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


def search_read(query: str) -> dict[str, Any]:
    """Search WhatsApp for a contact/group and return matching chat names using entity_match.
    
    This function searches and READS the visible matching chats without clicking or sending.
    Uses entity_match for intelligent fuzzy matching with case-insensitive, Unicode-normalized
    comparison, spelling correction, and confidence scoring.
    """
    term = (query or "").strip()
    if not term:
        return {"ok": False, "message": "a contact or group name to search for is required", "status": "no_query"}
    try:
        with _session() as session:
            focused = session.eval(_SEARCH_JS)
            if not isinstance(focused, dict) or not focused.get("ok"):
                return {"ok": False, "message": "could not find the WhatsApp search box"}
            typed = session.eval(_TYPE_JS % repr(term))
            if not isinstance(typed, dict) or not typed.get("ok"):
                return {"ok": False, "message": "could not type into the search box"}
            time.sleep(1.6)
            results = session.eval(_RESULTS_JS)
            if not isinstance(results, list):
                return {"ok": False, "message": "unexpected search results format", "candidates": []}
            
            candidates = []
            for r in results:
                if isinstance(r, dict):
                    name_val = r.get("name", "").strip()
                    full_text = r.get("fullText", "").strip()
                    if name_val:
                        candidates.append({"name": name_val, "fullText": full_text})
            
            if not candidates:
                # Clear search box
                try:
                    session.eval(_TYPE_JS % repr(""))
                except Exception:
                    pass
                return {
                    "ok": False,
                    "message": f"no WhatsApp chats found for {term!r}",
                    "status": "no_results",
                    "candidates": [],
                }
            
            # Use entity_match for intelligent fuzzy matching
            candidate_names = [c["name"] for c in candidates]
            match_result = entity_match.resolve_entity(term, candidate_names, domain="whatsapp")
            
            # Filter to only relevant matches (score >= MEDIUM threshold)
            matched_candidates = []
            for c in match_result.candidates:
                matched_candidates.append(c.label)
            
            # Clear search box
            try:
                session.eval(_TYPE_JS % repr(""))
            except Exception:
                pass
            
            if not matched_candidates:
                return {
                    "ok": False,
                    "message": f"no WhatsApp chat matched {term!r} with sufficient confidence (only message previews matched, which are never used)",
                    "status": "no_results",
                    "candidates": [],
                    "match_confidence": "LOW",
                    "match_reason": match_result.reason,
                }
            
            status = "found" if len(matched_candidates) == 1 else "ambiguous"
            if match_result.confidence == "HIGH":
                status = "found"
            elif match_result.confidence == "MEDIUM":
                status = "ambiguous" if len(matched_candidates) > 1 else "found"
            
            return {
                "ok": True,
                "message": f"{len(matched_candidates)} WhatsApp chat(s) visible for {term!r}: {', '.join(matched_candidates[:6])}",
                "status": status,
                "candidates": matched_candidates[:6],
                "match_confidence": match_result.confidence,
                "match_reason": match_result.reason,
            }
    except cdp.CDPError as exc:
        return {"ok": False, "message": str(exc), "status": "error"}
