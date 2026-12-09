"""Adaptive round budgets, persistent task checkpoints, and exact-data fidelity guards."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent / "data"
DEFAULT_CHECKPOINT_PATH = Path(
    os.environ.get("KYARA_CHECKPOINTS_PATH") or (DATA_DIR / "task_checkpoints.json")
)

_LOCK = threading.Lock()
_MAX_CHECKPOINTS = 50

# ── Adaptive budget policy ───────────────────────────────────────────────────
# Configurable via env vars, bounded by hard ceilings to prevent infinite loops.
BUDGET_TIERS: dict[str, dict[str, int]] = {
    "simple": {
        "initial_rounds": int(os.environ.get("KYARA_BUDGET_SIMPLE_ROUNDS", "10")),
        "hard_rounds": int(os.environ.get("KYARA_BUDGET_SIMPLE_MAX_ROUNDS", "12")),
        "tool_budget": int(os.environ.get("KYARA_BUDGET_SIMPLE_TOOLS", "20")),
        "time_budget_s": int(os.environ.get("KYARA_BUDGET_SIMPLE_SECONDS", "120")),
        "max_windows": 1,
    },
    "medium": {
        "initial_rounds": int(os.environ.get("KYARA_BUDGET_MEDIUM_ROUNDS", "20")),
        "hard_rounds": int(os.environ.get("KYARA_BUDGET_MEDIUM_MAX_ROUNDS", "24")),
        "tool_budget": int(os.environ.get("KYARA_BUDGET_MEDIUM_TOOLS", "40")),
        "time_budget_s": int(os.environ.get("KYARA_BUDGET_MEDIUM_SECONDS", "240")),
        "max_windows": 2,
    },
    "complex": {
        "initial_rounds": int(os.environ.get("KYARA_BUDGET_COMPLEX_ROUNDS", "30")),
        "hard_rounds": int(os.environ.get("KYARA_BUDGET_COMPLEX_MAX_ROUNDS", "36")),
        "tool_budget": int(os.environ.get("KYARA_BUDGET_COMPLEX_TOOLS", "60")),
        "time_budget_s": int(os.environ.get("KYARA_BUDGET_COMPLEX_SECONDS", "360")),
        "max_windows": 2,
    },
    "very_complex": {
        "initial_rounds": int(os.environ.get("KYARA_BUDGET_VCOMPLEX_ROUNDS", "30")),
        "hard_rounds": int(os.environ.get("KYARA_BUDGET_VCOMPLEX_MAX_ROUNDS", "36")),
        "tool_budget": int(os.environ.get("KYARA_BUDGET_VCOMPLEX_TOOLS", "60")),
        "time_budget_s": int(os.environ.get("KYARA_BUDGET_VCOMPLEX_SECONDS", "360")),
        "max_windows": 3,
    },
}

_VERY_COMPLEX_RE = re.compile(
    r"\b(?:all\s+of|every|batch|multiple|step\s+by\s+step|across\s+all|"
    r"end\s+to\s+end|entire|workflow|resume)\b",
    re.IGNORECASE,
)
_COMPLEX_UI_RE = re.compile(
    r"\b(?:save|contact|form|fill|register|create|edit|update|upload|export|"
    r"whatsapp|gmail|spreadsheet|sheet|browser|account|settings)\b",
    re.IGNORECASE,
)
_CHAIN_RE = re.compile(r"\b(?:and|then|after\s+that|aur|phir|uske\s+baad)\b|,", re.IGNORECASE)
_SIMPLE_ONLY_RE = re.compile(
    r"^\s*(?:what\s+is|who\s+is|reply\s+with|check\s+(?:battery|volume|ip|os)|"
    r"open\s+\w+|mute|unmute|pause|resume)\b",
    re.IGNORECASE,
)


def classify_complexity(
    user_text: str,
    messages: list[dict[str, Any]] | None = None,
    *,
    is_resumed: bool = False,
) -> dict[str, Any]:
    """Classify task complexity before execution and return its bounded budget."""
    text = (user_text or "").strip()
    if is_resumed or _VERY_COMPLEX_RE.search(text):
        tier = "very_complex"
    else:
        chains = len(_CHAIN_RE.findall(text))
        has_ui = bool(_COMPLEX_UI_RE.search(text))
        if chains >= 3 or (chains >= 2 and has_ui) or len(text) > 180:
            tier = "complex"
        elif chains >= 1 or has_ui or (messages and len(messages) > 6 and not _SIMPLE_ONLY_RE.match(text)):
            tier = "medium"
        else:
            tier = "simple"

    spec = BUDGET_TIERS[tier]
    return {
        "complexity": tier,
        "initial_rounds": spec["initial_rounds"],
        "current_budget": spec["initial_rounds"],
        "hard_rounds": spec["hard_rounds"],
        "tool_budget": spec["tool_budget"],
        "time_budget_s": spec["time_budget_s"],
        "max_windows": spec["max_windows"],
        "window_index": 1,
    }


def can_extend_budget(
    budget: dict[str, Any],
    *,
    rounds_used: int,
    has_progress: bool,
    step: int = 5,
) -> bool:
    """Extend current_budget only when measurable progress is occurring and ceiling allows."""
    if not has_progress:
        return False
    cur = int(budget.get("current_budget") or 0)
    hard = int(budget.get("hard_rounds") or cur)
    if cur >= hard:
        return False
    if (cur - rounds_used) > 2:
        return False
    budget["current_budget"] = min(hard, cur + max(1, step))
    return True


def budget_view(
    budget: dict[str, Any],
    *,
    rounds_used: int,
    tool_calls: int,
    started_monotonic: float,
    provider_errors: int = 0,
) -> dict[str, Any]:
    cur = int(budget.get("current_budget") or 10)
    return {
        "complexity": budget.get("complexity", "simple"),
        "initial_rounds": int(budget.get("initial_rounds") or cur),
        "current_budget": cur,
        "hard_rounds": int(budget.get("hard_rounds") or cur),
        "rounds_used": rounds_used,
        "remaining_rounds": max(0, cur - rounds_used),
        "tool_calls": tool_calls,
        "tool_budget": int(budget.get("tool_budget") or 20),
        "elapsed_s": round(max(0.0, time.monotonic() - started_monotonic), 1),
        "time_budget_s": int(budget.get("time_budget_s") or 120),
        "window_index": int(budget.get("window_index") or 1),
        "max_windows": int(budget.get("max_windows") or 1),
        "provider_errors": provider_errors,
    }


# ── Exact-data fidelity (phone numbers & protected numeric tokens) ───────────
_CONTIGUOUS_DIGITS_RE = re.compile(r"\b\d{6,15}\b")
_SPACED_PHONE_RE = re.compile(r"(?<!\d)(?:\+?\d[\d\s\-()]{5,18}\d)(?!\d)")


def extract_protected_numbers(text: str) -> list[str]:
    """Extract canonical digit strings (6-15 digits) from user text without guessing."""
    raw = str(text or "")
    found: list[str] = []
    seen: set[str] = set()

    def _add(digits: str) -> None:
        if 6 <= len(digits) <= 15 and digits not in seen:
            seen.add(digits)
            found.append(digits)

    for m in _CONTIGUOUS_DIGITS_RE.finditer(raw):
        _add(m.group(0))
    for m in _SPACED_PHONE_RE.finditer(raw):
        chunk = m.group(0)
        digits = re.sub(r"\D", "", chunk)
        _add(digits)
        # If formatted with country prefix + space (e.g. "+91 7667393215"), also keep explicit local part
        if " " in chunk.strip() or "-" in chunk.strip():
            for part in re.split(r"[\s\-()]+", chunk):
                part_d = re.sub(r"\D", "", part)
                if 6 <= len(part_d) <= 15:
                    _add(part_d)
    return found


def find_mismatched_numbers(value: Any, allowed_numbers: set[str]) -> list[str]:
    """Return any 6-15 digit sequence in ``value`` absent from ``allowed_numbers``."""
    if not allowed_numbers:
        return []
    mismatches: set[str] = set()

    def _scan(obj: Any) -> None:
        if isinstance(obj, str):
            for m in _CONTIGUOUS_DIGITS_RE.finditer(obj):
                seq = m.group(0)
                if seq not in allowed_numbers:
                    mismatches.add(seq)
            for m in _SPACED_PHONE_RE.finditer(obj):
                digits = re.sub(r"\D", "", m.group(0))
                if 6 <= len(digits) <= 15 and digits not in allowed_numbers:
                    # Only flag if it wasn't just two allowed numbers separated by punctuation
                    parts = [re.sub(r"\D", "", p) for p in re.split(r"[\s\-()]+", m.group(0)) if p]
                    if not (parts and all((not p or p in allowed_numbers) for p in parts)):
                        mismatches.add(digits)
        elif isinstance(obj, dict):
            for v in obj.values():
                _scan(v)
        elif isinstance(obj, (list, tuple)):
            for v in obj:
                _scan(v)

    _scan(value)
    return sorted(mismatches)


_NAME_KO_SE_RE = re.compile(
    r"\bko\s+([A-Za-z][A-Za-z0-9 .'\-]{0,48}?)\s+(?:naam\s+)?se\s+(?:whatsapp\s+(?:mein|me|par|pe|in|on)\s+)?save\b",
    re.IGNORECASE,
)

TIMEOUT_POLICY: dict[str, float] = {
    "model_api": 45.0,
    "uia_action": 35.0,
    "browser_nav": 60.0,
    "whatsapp_workflow": 90.0,
    "overall_task": 300.0,
}
_NAME_AS_RE = re.compile(
    r"\bas\s+([A-Za-z][A-Za-z0-9 .'\-]{0,48}?)(?:\s+(?:in|on)\s+whatsapp|\s+(?:and|aur)\s+send|\s*[.!]|$)",
    re.IGNORECASE,
)


def normalize_phone_digits(value: str) -> str:
    """Strip non-digits solely for comparison; never alters the stored user value."""
    return re.sub(r"\D", "", str(value or ""))


def phone_digits_match(expected: str, observed: str) -> bool:
    """True when observed field digits match expected digits without truncation."""
    exp = normalize_phone_digits(expected)
    obs = normalize_phone_digits(observed)
    if not exp or not obs:
        return False
    if exp == obs:
        return True
    # Allow WhatsApp's automatic country-code prefix (e.g. +91) only when all expected digits appear intact at the end
    return len(exp) >= 10 and len(obs) > len(exp) and obs.endswith(exp)


def extract_protected_names(text: str) -> list[str]:
    """Extract explicit contact names from save-contact requests verbatim."""
    raw = str(text or "")
    names: list[str] = []
    for pat in (_NAME_KO_SE_RE, _NAME_AS_RE):
        m = pat.search(raw)
        if m:
            cand = m.group(1).strip(" ,.'\"")
            if cand and cand not in names:
                names.append(cand)
    return names


def validate_exact_contact(
    expected_number: str,
    expected_name: str,
    user_text: str,
) -> dict[str, Any]:
    """Verify number and name against user_text before typing/saving."""
    clean_name = (expected_name or "").strip()
    digits = normalize_phone_digits(expected_number)
    if not clean_name:
        return {"ok": False, "error": "contact name is empty"}
    if not (6 <= len(digits) <= 15):
        return {"ok": False, "error": f"invalid phone number length ({len(digits)} digits)"}
    user_nums = extract_protected_numbers(user_text)
    if user_nums and digits not in user_nums and not any(phone_digits_match(u, digits) for u in user_nums):
        return {
            "ok": False,
            "error": f"number {expected_number!r} does not match user-provided number(s) {user_nums}",
        }
    user_names = extract_protected_names(user_text)
    if user_names and clean_name not in user_names:
        return {
            "ok": False,
            "error": f"name {clean_name!r} does not match user-provided name(s) {user_names}",
        }
    return {"ok": True, "name": clean_name, "number": expected_number.strip(), "digits": digits}


# ── Persistent checkpoint store ──────────────────────────────────────────────
def _read_all(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"sessions": {}}
    if not isinstance(raw, dict) or not isinstance(raw.get("sessions"), dict):
        return {"sessions": {}}
    return raw


def _write_all(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False, default=str)
    tmp.replace(path)


def new_task_id() -> str:
    return uuid.uuid4().hex[:12]


def save_checkpoint(
    session: str,
    checkpoint: dict[str, Any],
    *,
    path: Path | None = None,
) -> dict[str, Any]:
    target = Path(path) if path else DEFAULT_CHECKPOINT_PATH
    key = str(session or "default")
    record = {
        **checkpoint,
        "session": key,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    with _LOCK:
        data = _read_all(target)
        sessions = data.setdefault("sessions", {})
        sessions[key] = record
        while len(sessions) > _MAX_CHECKPOINTS:
            oldest = min(sessions.items(), key=lambda kv: str(kv[1].get("updated_at") or ""))[0]
            sessions.pop(oldest, None)
        _write_all(target, data)
    return record


def load_checkpoint(session: str, *, path: Path | None = None) -> dict[str, Any] | None:
    target = Path(path) if path else DEFAULT_CHECKPOINT_PATH
    key = str(session or "default")
    with _LOCK:
        data = _read_all(target)
        entry = data.get("sessions", {}).get(key)
        return dict(entry) if isinstance(entry, dict) else None


def clear_checkpoint(session: str, *, path: Path | None = None) -> bool:
    target = Path(path) if path else DEFAULT_CHECKPOINT_PATH
    key = str(session or "default")
    with _LOCK:
        data = _read_all(target)
        removed = data.get("sessions", {}).pop(key, None) is not None
        if removed:
            _write_all(target, data)
        return removed


def is_resumable(checkpoint: dict[str, Any] | None) -> bool:
    if not isinstance(checkpoint, dict):
        return False
    return str(checkpoint.get("status") or "") in {
        "checkpointed",
        "awaiting_approval",
        "awaiting_human_verification",
        "uncertain_recovery",
        "interrupted",
    }
