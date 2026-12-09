"""Universal semantic understanding layer — shared by every tool.

Runs BEFORE the per-app fastpath parsers. It canonicalizes natural, mixed,
imperfect phrasing into the clean command forms those parsers already handle,
and resolves conversational references from session context. It adds no
per-app grammar of its own: one normalizer, every application.

Design rules:
- Strip CONNECTOR phrases ("name of contact", "naam ke contact par",
  "message likhkar", "send karo" as glue) — they describe STRUCTURE, not
  content. Recipient/body tokens survive.
- Resolve references (usko/isko/unhe → last contact; usi/wahi/pichhla → last
  app/tab) from the caller-supplied context dict.
- Phonetic rescue ONLY when strongly supported: a lone "hay/he" as the whole
  message body next to a send verb becomes "Hi". User text is otherwise
  preserved exactly.
"""
from __future__ import annotations

import re
from typing import Any

# --- connector phrases: structure words, never content -----------------------
_META_PHRASES = [
    (r"\bname\s+of\s+(?:the\s+)?contact\b", " "),
    (r"\bnames?\s+of\s+contact\b", " "),
    (r"\bnaam\s+ke\s+contact\s+(?:par|pe|ka|ki)?\b", " ko "),
    (r"\bnaam\s+wale\s+contact\s+(?:par|pe)?\b", " "),
    (r"\bcontact\s+naam\s+(?:par|pe)?\b", " "),
    (r"\bcontact\s+(?:par|pe)\b", " "),
    (r"\bnaam\s+ke\s+(?:contact|person)\b", " "),
    (r"\bmessage\s+likhkar\b", "likhkar"),
    (r"\blikhkar\s+send\s+karo\b", "send karo"),
    (r"\blikh\s+ke\s+send\s+karo\b", "send karo"),
    (r"\blikhkar\s+bhejo\b", "bhejo"),
    (r"\blikh\s+ke\s+bhejo\b", "bhejo"),
    (r"\blikhkar\s+send\s+kar\s+do\b", "send kar do"),
    (r"\bhello\s+likhkar\b", "hello"),
    (r"\bhi\s+likhkar\b", "hi"),
    # "send Hi message to Sohrab" — "message" before "to <name>" is a noun
    # classifier for the body, not part of it.
    (r"\bsend\s+(.+?)\s+message\s+to\s+", r"send \1 to "),
    (r"\bsend\s+(.+?)\s+message\s+(?:to\s+)?", r"send \1 "),
    # a leading bare app mention before "Name ko …" is topical, not content
    (r"^(whatsapp|youtube|gmail|chrome|edge)\s+(?=\w+\s+ko\b)", ""),
    # "WhatsApp open karo WhatsApp Sohrab …" — the app re-statement after
    # "open karo" is topical; drop both when an action follows.
    (r"^(whatsapp|youtube|gmail|chrome|edge)\s+open\s+karo\s*,?\s*\1\s+", ""),
    # "WhatsApp open karo aur Sohrab ko …" — optional "aur/and" connector.
    # Any open-verb form (open karo / kholo / khol / khol do / launch karo):
    # the opening clause is an app instruction, NEVER part of the recipient —
    # the send tool itself opens the app, so drop the clause when a
    # name+ko/par send clause follows.
    (r"^(whatsapp|youtube|gmail|chrome|edge)\s+(?:open\s+(?:karo|kijiye|kar\s*do)|khol(?:o|iye|na|do|a)?(?:\s+(?:do|dijiye))?|launch\s+(?:karo|kijiye|kar\s*do))\s*,?\s*(?:aur|and|phir|then)?\s*(?=\S+\s+(?:ko|par|pe)\b.*\b(?:send|bhej|likh))", ""),
    # same open clause before a PLAY verb ("YouTube kholiye aur relaxing music
    # chalao"): the play tool itself opens/uses the app, so the clause drops.
    (r"^(whatsapp|youtube|gmail|chrome|edge)\s+(?:open\s+(?:karo|kijiye|kar\s*do)|khol(?:o|iye|na|do|a)?(?:\s+(?:do|dijiye))?|launch\s+(?:karo|kijiye|kar\s*do))\s*,?\s*(?:aur|and|phir|then)?\s*(?=[^.]*(?:play|chalao|bajao|sunao))", ""),
]

# duplicate-app cleanup: "WhatsApp open karo WhatsApp Sohrab ..." → the second
# "WhatsApp" is a topic restatement, not content, when followed by a name+par.
_DUP_APP_RE = re.compile(
    r"\b(whatsapp|youtube|chrome|edge|gmail|notepad|calculator)\b(\s+\1\b)+", re.I
)

# --- reference resolution -----------------------------------------------------
_PRONOUN_RE = re.compile(r"\b(us\s*ko|usko|is\s*ko|isko|un\s*ko|unhe|us\s*bnd|usse)\b", re.I)
_SAME_RE = re.compile(r"\b(wahi|usi|same|pichhla\s+wala|pichle\s+wale|that\s+tab|that\s+app)\b", re.I)

# --- phonetic rescue (strongly supported only) --------------------------------
_LONE_HAY_RE = re.compile(
    r"(?:(?:ko|par|pe)\s+|\bsend\b|\bbhejo\b|\bbhej\s*do\b|\blikhkar\b|\blikh\s*ke\b)"
    r"[^\w(]*(?:hay|he|hii?)\b(?!\s*(?:ka|ki|ke|naam))",
    re.I,
)

_APP_CANON = {
    "whats app": "WhatsApp",
    "whatapp": "WhatsApp",
    "watsapp": "WhatsApp",
    "you tube": "YouTube",
    "utube": "YouTube",
    "notes pad": "Notepad",
    "kalkuletar": "Calculator",
}


def _canon_apps(text: str) -> str:
    for bad, good in _APP_CANON.items():
        text = re.sub(rf"\b{re.escape(bad)}\b", good, text, flags=re.I)
    return text


def has_unresolved_pronoun(text: str) -> bool:
    """True when a contact-pronoun survived without a context referent — the
    utterance needs a model-loop clarify, never a literal-pronoun send."""
    return bool(_PRONOUN_RE.search(text or ""))


def normalize(message: str, ctx: dict[str, Any] | None) -> tuple[str, list[str]]:
    """Return (canonical_text, notes). Purely deterministic, context-aware."""
    text = (message or "").strip()
    notes: list[str] = []
    if not text:
        return text, notes

    # 1. common app-name transcription variants
    canon = _canon_apps(text)
    if canon != text:
        notes.append("app-name canonicalized")
        text = canon

    # 2. strip duplicated app mentions ("WhatsApp open karo WhatsApp Sohrab …")
    dedup = _DUP_APP_RE.sub(r"\1", text)
    if dedup != text:
        notes.append("duplicate app mention collapsed")
        text = dedup

    # 3. reference resolution (needs ctx)
    low = text.lower()
    last_contact = str((ctx or {}).get("whatsapp_contact") or (ctx or {}).get("last_contact") or "")
    if last_contact:
        pron = _PRONOUN_RE.search(text)
        if pron:
            # "usko ek message bhejo ki ..." → "Sohrab ko ek message bhejo ki ..."
            text = text[: pron.start()] + last_contact + " ko" + text[pron.end() :]
            notes.append(f"resolved pronoun -> {last_contact}")
    if _SAME_RE.search(low):
        last_app = str((ctx or {}).get("window") or (ctx or {}).get("app") or "")
        if last_app and re.search(r"\b(?:tab|app|window)\b", low):
            text = re.sub(r"\b(?:that|wahi|usi|pichhla\s+wala|pichle\s+wale)\s+(?:tab|app|window)\b",
                          last_app, text, flags=re.I)
            notes.append(f"resolved same-reference -> {last_app}")
        elif re.search(r"\bthat\s+tab\b", low):
            # No known last tab: "that tab" safely means the currently active one —
            # drop the reference so the parser issues a targetless close (current).
            text = re.sub(r"\bthat\s+tab\b", "tab", text, flags=re.I)
            notes.append("that tab -> current tab (no prior reference)")

    # 4. connector-phrase stripping
    for pattern, repl in _META_PHRASES:
        new = re.sub(pattern, repl, text, flags=re.I)
        if new != text:
            notes.append(f"stripped connector /{pattern}/")
            text = new

    # 5. collapse whitespace repeats + stuttered words ("send send", "the the")
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\b(\w+)(\s+\1\b)+", r"\1", text, flags=re.I)

    # 6. phonetic rescue: lone "hay" as message content near a send verb
    if _LONE_HAY_RE.search(text):
        text = re.sub(r"\b(hay|he)\b", "Hi", text, flags=re.I)
        notes.append("phonetic hay->Hi")
    return text, notes
