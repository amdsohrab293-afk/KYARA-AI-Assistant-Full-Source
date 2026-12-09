"""Persistent user preferences and corrections, stored across restarts.

Durable JSON store under ``data/memory.json``. Never holds credentials.
Rules are addressed by a slug key so a re-statement overwrites instead of
duplicating, and ``forget`` removes exactly one rule.
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any

_DIR = Path(__file__).resolve().parent / "data"
_PATH = _DIR / "memory.json"
_LOCK = threading.Lock()


def _load() -> dict[str, Any]:
    try:
        with _PATH.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict) and isinstance(data.get("rules"), list):
            return data
    except (OSError, ValueError):
        pass
    return {"rules": []}


def _save(data: dict[str, Any]) -> None:
    _DIR.mkdir(parents=True, exist_ok=True)
    tmp = _PATH.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=1)
    tmp.replace(_PATH)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or f"rule-{int(time.time())}"


_PATTERNS = [
    # "whenever I say play a song without naming it, play Barsaat"
    re.compile(
        r"(?:whenever|jab(?:\s+bhi)?|every\s+time)\s+i\s+(?:say|ask|bolu|boon|kahoon)[^,;.]*?,?\s*"
        r"(?:then\s+)?(?:play|bajao|chalao|laga(?:o|na)?)\s*(?P<value>[^,.;!?]+)",
        re.IGNORECASE,
    ),
    # "my default song is X" / "default song X hai"
    re.compile(
        r"(?:my\s+)?default\s+(?:song|video|gaana|gana)\s+(?:is|:|=)?\s*(?P<value>[^,.;!?]+)",
        re.IGNORECASE,
    ),
    # "remember (that )?..." / "yaad rakho ..."
    re.compile(
        r"(?:remember(?:\s+that)?|yaad\s+rakh(?:o|na|na)?|note\s+down)\s*[:\-]?\s*(?P<value>.+)",
        re.IGNORECASE,
    ),
]

_FORGET_RE = re.compile(
    r"(?:forget|delete|remove|bhool\s+jao|bhul\s+jao|delete\s+karo)\s+(?:my\s+)?"
    r"(?:the\s+)?(?:default\s+(?:song|video|gaana)|preference|rule|remember(?:ed)?\s*(?:rule)?)\s*"
    r"(?:about|for|of)?\s*(?P<key>.*)",
    re.IGNORECASE,
)


def remember(value: str, key: str = "", kind: str = "preference") -> dict[str, Any]:
    """Store one rule; an existing rule with the same key is replaced."""
    value = (value or "").strip()
    if not value:
        return {"ok": False, "message": "nothing to remember"}
    key = _slug(key or value[:48])
    with _LOCK:
        data = _load()
        rules = [r for r in data["rules"] if r.get("key") != key]
        rules.append(
            {
                "key": key,
                "kind": kind,
                "value": value,
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "hits": 0,
            }
        )
        data["rules"] = rules[-200:]
        _save(data)
    return {"ok": True, "key": key, "value": value, "message": f"remembered: {value}"}


def forget(key: str = "") -> dict[str, Any]:
    """Remove one rule by key fragment; empty key removes the default song."""
    with _LOCK:
        data = _load()
        kept, removed = [], []
        for rule in data["rules"]:
            hay = f"{rule.get('key', '')} {rule.get('value', '')}".lower()
            if key and key.lower() in hay:
                removed.append(rule)
            elif not key and "default" in hay:
                removed.append(rule)
            else:
                kept.append(rule)
        data["rules"] = kept
        _save(data)
    if not removed:
        return {"ok": False, "message": "no matching rule to forget"}
    return {
        "ok": True,
        "removed": [r["value"] for r in removed][:5],
        "message": f"forgot {len(removed)} rule(s): " + "; ".join(str(r["value"]) for r in removed[:3]),
    }


def recall(query: str, limit: int = 4) -> list[dict[str, Any]]:
    """Rules relevant to a command: token overlap on key+value."""
    tokens = [t for t in re.split(r"[^a-z0-9]+", query.lower()) if len(t) > 2]
    with _LOCK:
        data = _load()
    scored = []
    for rule in data["rules"]:
        hay = f"{rule.get('key', '')} {rule.get('value', '')}".lower()
        overlap = sum(1 for t in tokens if t in hay)
        if overlap or not tokens:
            scored.append({"overlap": overlap, "hits": rule.get("hits", 0), **rule})
    scored.sort(key=lambda r: (r["overlap"], r["hits"]), reverse=True)
    return [{k: v for k, v in r.items() if k not in ("overlap",)} for r in scored[:limit]]


def default_song() -> str:
    """The saved default song, or '' (used only when no song was named)."""
    with _LOCK:
        data = _load()
    for rule in reversed(data["rules"]):
        if "default" in str(rule.get("key", "")) or "default" in str(rule.get("value", "")).lower():
            value = str(rule.get("value", ""))
            match = re.search(r"(?:play|bajao|chalao|laga(?:o|na)?)\s+(.+)", value, re.IGNORECASE)
            return (match.group(1) if match else value).strip()
    return ""


def detect_and_store(message: str) -> dict[str, Any] | None:
    """If the message is a preference/correction/forget, apply it. None otherwise."""
    text = (message or "").strip()
    if not text:
        return None
    forget_match = _FORGET_RE.search(text)
    if forget_match and len(text) < 120:
        return forget((forget_match.group("key") or "").strip())
    if len(text) > 200:
        return None
    for pattern in _PATTERNS:
        match = pattern.search(text)
        if match:
            value = (match.group("value") or "").strip()
            if pattern is _PATTERNS[0]:
                # "Whenever I say X, play Y" — the rule is the LAST play-clause
                # (Y), not the description of when it applies (X).
                plays = re.findall(r"(?:play|bajao|chalao|laga(?:o|na)?)\s+([^,.;!?]+)", text, re.IGNORECASE)
                if len(plays) >= 2:
                    value = plays[-1].strip()
            kind = "default_song" if "default" in text.lower() or "whenever" in text.lower() or "jab" in text.lower() else "preference"
            key = "default-song" if kind == "default_song" else ""
            return remember(value, key=key or value[:48], kind=kind)
    return None


def stats() -> dict[str, Any]:
    with _LOCK:
        data = _load()
    return {"rules": len(data["rules"]), "path": str(_PATH)}
