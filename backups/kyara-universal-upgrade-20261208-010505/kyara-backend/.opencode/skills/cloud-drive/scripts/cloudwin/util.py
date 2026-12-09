from __future__ import annotations

import json
from typing import Any


def ok(message: str = "", **fields: Any) -> dict[str, Any]:
    result: dict[str, Any] = {"ok": True, "message": message}
    result.update(fields)
    return result


def fail(message: str, **fields: Any) -> dict[str, Any]:
    result: dict[str, Any] = {"ok": False, "message": message, "error": message}
    result.update(fields)
    return result


def emit(result: dict[str, Any], as_json: bool = False) -> int:
    if as_json:
        print(json.dumps(result, indent=2, default=str))
    else:
        print(result.get("message") or ("ok" if result.get("ok") else "failed"))
    return 0 if result.get("ok") else 1


def require_force(force: bool, action: str) -> dict[str, Any] | None:
    if not force:
        return fail(f"{action} is destructive and needs an explicit --force flag")
    return None


def clip(text: str, limit: int = 500) -> str:
    flat = " ".join((text or "").split())
    if len(flat) <= limit:
        return flat
    return flat[: limit - 3] + "..."
