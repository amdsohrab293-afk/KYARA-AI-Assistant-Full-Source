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


_STOP_TOKENS = {
    "and", "the", "for", "you", "this", "that", "with", "from", "now", "when",
    "who", "are", "not", "can", "use", "karo", "hai", "mein", "par", "aur",
}


def _tokens(text: str) -> set[str]:
    return {
        t for t in re.split(r"[^a-z0-9]+", str(text or "").lower())
        if len(t) > 2 and t not in _STOP_TOKENS
    }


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
        action: str = "",
        source: str = "user_correction",
        confidence: float = 1.0,
        verified: bool = True,
    ) -> dict[str, Any]:
        if _has_secret(mistake) or _has_secret(correct):
            return {"ok": False, "message": "refusing to store a rule that contains a credential"}
        if not confirmed and not verified:
            return {"ok": False, "saved": False, "message": "refusing to store an unverified discovery"}
        if is_temporary(f"{mistake} {correct} {trigger}"):
            return {
                "ok": False,
                "saved": False,
                "message": "that sounds temporary, so it was not saved as a permanent rule",
            }
        async with self._lock:
            wanted_action = str(action or "")
            for existing in self._data.values():
                existing_action = str(existing.get("action") or "")
                if not existing_action and wanted_action == "pc_open_url":
                    existing_action = "pc_open_url"
                if (
                    existing.get("active", True)
                    and existing_action == wanted_action
                    and str(existing.get("correct") or "").strip().lower()
                    == _scrub(correct).strip().lower()
                ):
                    existing["updated"] = time.time()
                    self._write()
                    return {
                        "ok": True,
                        "rule": dict(existing),
                        "duplicate": True,
                        "message": f"rule {existing['id']} already covers that",
                    }
            rule_id = uuid.uuid4().hex[:12]
            now = time.time()
            rule = {
                "id": rule_id,
                "mistake": _scrub(mistake)[:400],
                "correct": _scrub(correct)[:400],
                "trigger": _scrub(trigger)[:200],
                "action": _scrub(action)[:60],
                "scope": _scrub(scope)[:80] or "global",
                "active": True,
                "confirmed": bool(confirmed),
                "verified": bool(verified),
                "source": _scrub(source)[:40] or "user_correction",
                "confidence": max(0.0, min(1.0, float(confidence))),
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

    async def enable(self, rule_id: str) -> dict[str, Any]:
        async with self._lock:
            rule = self._data.get(rule_id)
            if rule is None:
                return {"ok": False, "message": f"no rule {rule_id}"}
            rule["active"] = True
            rule["updated"] = time.time()
            self._write()
            return {"ok": True, "message": f"enabled rule {rule_id}"}

    async def disable(self, rule_id: str) -> dict[str, Any]:
        result = await self.update(rule_id, active=False)
        if result.get("ok"):
            result["message"] = f"disabled rule {rule_id}"
        return result

    async def delete(self, rule_id: str) -> dict[str, Any]:
        async with self._lock:
            if self._data.pop(rule_id, None) is None:
                return {"ok": False, "message": f"no rule {rule_id}"}
            self._write()
            return {"ok": True, "message": f"deleted rule {rule_id}"}

    def match_sync(self, text: str, scope: str = "", action: str = "") -> dict[str, Any]:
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
            rule_action = str(rule.get("action") or "")
            if action and rule_action not in (action, ""):
                continue
            haystack = _tokens(
                f"{rule.get('trigger', '')} {rule.get('mistake', '')} {rule.get('correct', '')}"
            )
            if wanted & haystack:
                hits.append(dict(rule))
        if not hits:
            return {"ok": True, "rule": None, "conflict": False}
        # Only rules targeting the same action (or both untyped) can conflict with each other
        by_action: dict[str, list[dict[str, Any]]] = {}
        for h in hits:
            by_action.setdefault(str(h.get("action") or ""), []).append(h)
        for group in by_action.values():
            behaviours = {str(h.get("correct") or "").strip().lower() for h in group}
            if len(behaviours) > 1:
                return {
                    "ok": False,
                    "rule": None,
                    "conflict": True,
                    "candidates": group,
                    "message": "two saved rules disagree; please confirm which one applies",
                }
        return {"ok": True, "rule": hits[0], "conflict": False}

    async def match(self, text: str, scope: str = "", action: str = "") -> dict[str, Any]:
        """Return the single applicable rule, or a conflict when two disagree."""
        async with self._lock:
            return self.match_sync(text, scope, action=action)


RULE_ACTIONS = (
    "pc_open_url",
    "pc_open_app",
    "pc_app_focus",
    "pc_explorer",
    "pc_mouse",
    "pc_win_keys",
    "pc_type",
)

_BROWSER_WORDS = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "edge",
    "microsoft edge": "edge",
    "brave": "brave",
}


def _browser_in(text: str) -> str:
    low = str(text or "").lower()
    for word, name in _BROWSER_WORDS.items():
        if re.search(rf"\b{re.escape(word)}\b", low):
            return name
    return ""


def extract_correction(text: str) -> dict[str, str]:
    """Split a correction sentence into trigger, wrong behaviour and right behaviour."""
    raw = str(text or "").strip()
    low = raw.lower()
    wrong = ""
    right = ""
    for word, name in _BROWSER_WORDS.items():
        if re.search(rf"\b{re.escape(word)}\b", low):
            if not right:
                right = name
            elif not wrong:
                wrong = name
    negated = re.search(
        r"\b(?:not|nahi|nahin|mat|instead of|ke bajaye|ki jagah)\b[^.!,;]*?"
        r"\b(chrome|edge|brave)\b",
        low,
    )
    if negated:
        wrong = _BROWSER_WORDS.get(negated.group(1), wrong)
        right = _browser_in(re.sub(rf"\b{negated.group(1)}\b", "", low)) or right
    trigger = ""
    for word in ("browser", "youtube", "whatsapp", "notepad", "explorer", "gmail"):
        if word in low:
            trigger = word
            break
    action = "pc_open_url" if trigger in ("browser", "youtube") or right else ""
    return {
        "trigger": trigger,
        "mistake": wrong or raw[:200],
        "correct": right or raw[:200],
        "action": action,
    }


def resolve(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Apply the single applicable active rule to a tool call, or report a conflict."""
    if tool not in RULE_ACTIONS:
        return {"ok": True, "arguments": arguments, "applied": [], "conflict": False}
    args = dict(arguments or {})
    candidates = [
        rule
        for rule in store._data.values()
        if rule.get("active", True)
        and (
            str(rule.get("action") or "") == tool
            or (
                not str(rule.get("action") or "")
                and tool == "pc_open_url"
                and _browser_in(rule.get("correct", ""))
            )
        )
    ]
    if not candidates:
        return {"ok": True, "arguments": args, "applied": [], "conflict": False}
    if tool == "pc_open_url":
        if str(args.get("browser") or "").strip():
            return {"ok": True, "arguments": args, "applied": [], "conflict": False}
        choices = {_browser_in(rule.get("correct", "")) for rule in candidates}
        choices.discard("")
        if len(choices) > 1:
            return {
                "ok": False,
                "arguments": args,
                "applied": [],
                "conflict": True,
                "candidates": candidates,
                "message": "two saved rules disagree about the browser; please confirm which one applies",
            }
        if len(choices) == 1:
            chosen = choices.pop()
            args["browser"] = chosen
            applied = [r for r in candidates if _browser_in(r.get("correct", "")) == chosen]
            return {"ok": True, "arguments": args, "applied": applied, "conflict": False}
    return {"ok": True, "arguments": args, "applied": [], "conflict": False}


store = RuleStore()
