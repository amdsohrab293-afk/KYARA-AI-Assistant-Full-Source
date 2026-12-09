from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from typing import Any

from config import BASE_DIR

RULES_FILE = BASE_DIR / "learned_rules.json"
MAX_RULES = 200

_SECRET_PATTERNS = (
    re.compile(r"nvapi-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\b\d{8,10}:[A-Za-z0-9_\-]{30,}\b"),
    re.compile(r"(?i)\b(?:password|passwd|pwd|token|secret|api[_ ]?key|cookie)\b\s*[:=]\s*\S+"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{12,}"),
)

_REMEMBER_MARKERS = (
    "yaad rakhna",
    "yaad rakho",
    "yaad rakh",
    "remember this",
    "remember that",
    "remember it",
    "next time",
    "agle baar",
    "aage se",
    "always use",
    "hamesha",
    "dobara mat",
    "dubara mat",
    "never again",
    "keep in mind",
    "note kar lo",
    "note karle",
)

_TEMPORARY_MARKERS = (
    "just this once",
    "sirf is baar",
    "bas is baar",
    "only for now",
    "abhi ke liye",
    "for now",
    "is baar ke liye",
)

_UPDATE_MARKERS = ("update karo", "update this rule", "badal do", "change the rule", "rule update")
_DISABLE_MARKERS = ("disable karo", "disable this rule", "band karo rule", "rule disable")
_DELETE_MARKERS = ("bhool jao", "bhool ja", "forget this", "forget the rule", "delete the rule", "rule delete")
_LIST_MARKERS = ("rules dikhao", "show my rules", "saved rules", "learned rules", "meri rules", "rules batao")


def _scrub(text: str) -> str:
    """Strip anything that looks like a credential before it can be stored."""
    out = str(text or "")
    for pattern in _SECRET_PATTERNS:
        out = pattern.sub("<redacted>", out)
    return out.strip()


def _has_secret(text: str) -> bool:
    return any(pattern.search(str(text or "")) for pattern in _SECRET_PATTERNS)


def wants_remember(text: str) -> bool:
    low = str(text or "").lower()
    return any(marker in low for marker in _REMEMBER_MARKERS)


def is_temporary(text: str) -> bool:
    low = str(text or "").lower()
    return any(marker in low for marker in _TEMPORARY_MARKERS)


def _tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", str(text or "").lower()) if len(t) > 2}


class RuleStore:
    """Persistent correction rules learned from explicit user instructions."""

    def __init__(self, path=RULES_FILE) -> None:
        self._path = path
        self._lock = asyncio.Lock()
        self._data: dict[str, dict[str, Any]] = self._read()

    def _read(self) -> dict[str, dict[str, Any]]:
        if not self._path.is_file():
            return {}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return {str(k): v for k, v in raw.items() if isinstance(v, dict)}

    def _write(self) -> None:
        try:
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._data, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._path)
        except OSError:
            pass

    def _trim(self) -> None:
        if len(self._data) <= MAX_RULES:
            return
        oldest = sorted(self._data, key=lambda k: self._data[k].get("updated", 0))
        for stale in oldest[: len(self._data) - MAX_RULES]:
            self._data.pop(stale, None)

    async def all(self) -> list[dict[str, Any]]:
        async with self._lock:
            return [dict(v) for v in self._data.values()]

    async def active(self) -> list[dict[str, Any]]:
        async with self._lock:
            return [dict(v) for v in self._data.values() if v.get("active", True)]

    async def add(
        self,
        mistake: str,
        correct: str,
        trigger: str = "",
        scope: str = "global",
        confirmed: bool = True,
    ) -> dict[str, Any]:
        if _has_secret(mistake) or _has_secret(correct):
            return {"ok": False, "message": "refusing to store a rule that contains a credential"}
        if is_temporary(f"{mistake} {correct} {trigger}"):
            return {
                "ok": False,
                "saved": False,
                "message": "that sounds temporary, so it was not saved as a permanent rule",
            }
        async with self._lock:
            rule_id = uuid.uuid4().hex[:12]
            now = time.time()
            rule = {
                "id": rule_id,
                "mistake": _scrub(mistake)[:400],
                "correct": _scrub(correct)[:400],
                "trigger": _scrub(trigger)[:200],
                "scope": _scrub(scope)[:80] or "global",
                "active": True,
                "confirmed": bool(confirmed),
                "created": now,
                "updated": now,
            }
            self._data[rule_id] = rule
            self._trim()
            self._write()
            return {"ok": True, "rule": dict(rule), "message": f"saved rule {rule_id}"}

    async def update(self, rule_id: str, **fields: Any) -> dict[str, Any]:
        async with self._lock:
            rule = self._data.get(rule_id)
            if rule is None:
                return {"ok": False, "message": f"no rule {rule_id}"}
            for name in ("mistake", "correct", "trigger", "scope"):
                if name in fields and fields[name] is not None:
                    value = _scrub(fields[name])
                    if _has_secret(value):
                        return {"ok": False, "message": "refusing to store a credential"}
                    rule[name] = value[:400]
            if "active" in fields and fields["active"] is not None:
                rule["active"] = bool(fields["active"])
            rule["updated"] = time.time()
            self._write()
            return {"ok": True, "rule": dict(rule), "message": f"updated rule {rule_id}"}

    async def disable(self, rule_id: str) -> dict[str, Any]:
        return await self.update(rule_id, active=False)

    async def delete(self, rule_id: str) -> dict[str, Any]:
        async with self._lock:
            if self._data.pop(rule_id, None) is None:
                return {"ok": False, "message": f"no rule {rule_id}"}
            self._write()
            return {"ok": True, "message": f"deleted rule {rule_id}"}

    def match_sync(self, text: str, scope: str = "") -> dict[str, Any]:
        """Synchronous rule lookup, safe because the event loop is single-threaded."""
        wanted = _tokens(text)
        if not wanted:
            return {"ok": True, "rule": None, "conflict": False}
        hits: list[dict[str, Any]] = []
        for rule in self._data.values():
            if not rule.get("active", True):
                continue
            rule_scope = str(rule.get("scope") or "global")
            if rule_scope not in ("global", "") and scope and rule_scope != scope:
                continue
            haystack = _tokens(
                f"{rule.get('trigger', '')} {rule.get('mistake', '')} {rule.get('correct', '')}"
            )
            if wanted & haystack:
                hits.append(dict(rule))
        if not hits:
            return {"ok": True, "rule": None, "conflict": False}
        behaviours = {str(h.get("correct") or "").strip().lower() for h in hits}
        if len(behaviours) > 1:
            return {
                "ok": False,
                "rule": None,
                "conflict": True,
                "candidates": hits,
                "message": "two saved rules disagree; please confirm which one applies",
            }
        return {"ok": True, "rule": hits[0], "conflict": False}

    async def match(self, text: str, scope: str = "") -> dict[str, Any]:
        """Return the single applicable rule, or a conflict when two disagree."""
        async with self._lock:
            return self.match_sync(text, scope)


store = RuleStore()
