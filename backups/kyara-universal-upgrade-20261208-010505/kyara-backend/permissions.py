"""Unified autonomy levels layered over the existing policy engine.

Levels
  1  read-only                     -> automatic
  2  reversible routine            -> automatic
  3  multi-step automation         -> automatic within scope/limits
  4  sensitive external/irreversible -> explicit confirmation
  5  financial/credential/destructive -> strong confirmation

The four existing policy categories map onto these levels, so every tool keeps
its current classification. This module adds the level view, user-adjustable
overrides, an auditable decision log and the inspection surface. It never
bypasses policy: ``decide`` always defers to ``policy.classify`` for the base
category and only ever *raises* the required level through overrides.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import policy

DATA_DIR = Path(__file__).resolve().parent / "data"
OVERRIDES_PATH = DATA_DIR / "permissions.json"
AUDIT_PATH = DATA_DIR / "audit_log.jsonl"

LEVEL_READ_ONLY = 1
LEVEL_REVERSIBLE = 2
LEVEL_MULTISTEP = 3
LEVEL_SENSITIVE = 4
LEVEL_CRITICAL = 5

LEVELS = {
    LEVEL_READ_ONLY: "read-only",
    LEVEL_REVERSIBLE: "reversible routine",
    LEVEL_MULTISTEP: "multi-step automation",
    LEVEL_SENSITIVE: "sensitive external or irreversible",
    LEVEL_CRITICAL: "financial, credential, security-critical or destructive",
}

# Existing categories -> autonomy level. Behaviour is unchanged: levels 1-3 run
# automatically, 4-5 require confirmation, exactly as NEEDS_APPROVAL does today.
_CATEGORY_LEVEL = {
    policy.READ_ONLY: LEVEL_READ_ONLY,
    policy.HARMLESS_REVERSIBLE: LEVEL_REVERSIBLE,
    policy.SENSITIVE_SIDE_EFFECT: LEVEL_SENSITIVE,
    policy.DESTRUCTIVE_OR_FINANCIAL: LEVEL_CRITICAL,
}

# Tools that are multi-step by nature but still reversible: they run without a
# prompt, at level 3, so the level view is honest about what they do.
_MULTISTEP_TOOLS = {
    "pc_task_run",
    "pc_whatsapp_search",
    "pc_browser",
    "pc_files_copy",
    "pc_files_move",
    "pc_files_mkdir",
    "pc_youtube_play",
    "gmail_login",
    # Hub calls are automatic but scoped: provider, endpoint and caps are fixed
    # by the catalog, so level 3 ("automatic within scope/limits") is honest.
    "pc_api_call",
}

# Never auto-executable regardless of overrides: these are level 5 by nature.
_ALWAYS_CRITICAL = {
    "pc_files_delete",
    "pc_cred_write",
    "pc_cred_delete",
    "pc_system",
}

_LOCK = threading.Lock()


def _load_overrides() -> dict[str, int]:
    try:
        raw = json.loads(OVERRIDES_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    tools = raw.get("tools") if isinstance(raw, dict) else None
    if not isinstance(tools, dict):
        return {}
    out: dict[str, int] = {}
    for name, level in tools.items():
        try:
            value = int(level)
        except (TypeError, ValueError):
            continue
        if LEVEL_READ_ONLY <= value <= LEVEL_CRITICAL:
            out[str(name)] = value
    return out


def _load_raw() -> dict[str, Any]:
    try:
        raw = json.loads(OVERRIDES_PATH.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def is_standing_approved(tool: str, scope: str = "") -> bool:
    """Return True only when a narrowly scoped standing approval is recorded."""
    raw = _load_raw()
    standing = raw.get("standing_approvals")
    if not isinstance(standing, dict):
        return False
    entry = standing.get(str(tool or ""))
    if not isinstance(entry, dict) or entry.get("approved") is not True:
        return False
    if scope and str(entry.get("scope") or "") != scope:
        return False
    return True


def _save_overrides(tools: dict[str, int]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    raw = _load_raw()
    payload: dict[str, Any] = {"tools": tools, "updated": time.strftime("%Y-%m-%dT%H:%M:%S")}
    if isinstance(raw.get("standing_approvals"), dict):
        payload["standing_approvals"] = raw["standing_approvals"]
    tmp = OVERRIDES_PATH.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=1)
    tmp.replace(OVERRIDES_PATH)


def level_for(tool: str, arguments: dict[str, Any] | None = None) -> int:
    """Resolve the autonomy level for one tool call."""
    name = str(tool or "")
    if name in _ALWAYS_CRITICAL:
        return LEVEL_CRITICAL
    overrides = _load_overrides()
    if name in overrides:
        # An override may only raise the level, never lower a critical tool.
        base = _CATEGORY_LEVEL.get(policy.classify(name, arguments=arguments), LEVEL_SENSITIVE)
        return max(base, overrides[name])
    category = policy.classify(name, arguments=arguments)
    level = _CATEGORY_LEVEL.get(category, LEVEL_SENSITIVE)
    if level == LEVEL_REVERSIBLE and name in _MULTISTEP_TOOLS:
        return LEVEL_MULTISTEP
    return level


def requires_confirmation(level: int) -> bool:
    return level >= LEVEL_SENSITIVE


def decide(tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Full decision for one call: level, category, confirmation requirement."""
    category = policy.classify(tool, arguments=arguments)
    level = level_for(tool, arguments)
    return {
        "tool": str(tool or ""),
        "category": category,
        "level": level,
        "level_name": LEVELS.get(level, "unknown"),
        "confirmation_required": requires_confirmation(level),
        "automatic": not requires_confirmation(level),
    }


def audit(tool: str, decision: dict[str, Any], outcome: str, request_id: str = "") -> None:
    """Append one decision to the audit log. Never records arguments or secrets."""
    record = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "tool": decision.get("tool") or str(tool or ""),
        "level": decision.get("level"),
        "category": decision.get("category"),
        "confirmation_required": bool(decision.get("confirmation_required")),
        "outcome": str(outcome or ""),
        "request_id": str(request_id or ""),
    }
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            with AUDIT_PATH.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def set_level(tool: str, level: int) -> dict[str, Any]:
    """Raise or clear a tool's required level. Cannot lower a critical tool."""
    name = str(tool or "").strip()
    if not name:
        return {"ok": False, "error": "a tool name is required"}
    try:
        value = int(level)
    except (TypeError, ValueError):
        return {"ok": False, "error": "level must be 1-5"}
    if not LEVEL_READ_ONLY <= value <= LEVEL_CRITICAL:
        return {"ok": False, "error": "level must be 1-5"}
    if name in _ALWAYS_CRITICAL and value < LEVEL_CRITICAL:
        return {"ok": False, "error": f"{name} is always level {LEVEL_CRITICAL}"}
    with _LOCK:
        tools = _load_overrides()
        tools[name] = value
        _save_overrides(tools)
    return {"ok": True, "tool": name, "level": value, "level_name": LEVELS[value]}


def clear_level(tool: str) -> dict[str, Any]:
    name = str(tool or "").strip()
    with _LOCK:
        tools = _load_overrides()
        removed = tools.pop(name, None)
        _save_overrides(tools)
    return {"ok": True, "tool": name, "removed": removed is not None}


def snapshot() -> dict[str, Any]:
    """Inspectable permission state for the UI."""
    overrides = _load_overrides()
    return {
        "levels": {str(k): v for k, v in LEVELS.items()},
        "overrides": overrides,
        "always_critical": sorted(_ALWAYS_CRITICAL),
        "multistep": sorted(_MULTISTEP_TOOLS),
        "audit_path": str(AUDIT_PATH),
        "overrides_path": str(OVERRIDES_PATH),
    }


def recent_audit(limit: int = 50) -> list[dict[str, Any]]:
    try:
        lines = AUDIT_PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in lines[-max(1, int(limit)):]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out
