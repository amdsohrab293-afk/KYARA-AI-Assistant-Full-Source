"""Hard per-provider request caps for the API Hub.

Three independent windows (minute, day, month) are counted per provider and
checked *before* dispatch. When a window is exhausted the call is refused
locally: there is no retry, no overflow and no paid-tier branch anywhere in
this module, so a cap can never silently turn into a bill.

Counters persist in a small JSON file so a restart does not reset the month.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent / "data"
DEFAULT_PATH = Path(os.environ.get("KYARA_API_HUB_USAGE") or (DATA_DIR / "api_hub_usage.json"))

_LOCK = threading.Lock()

MINUTE = "requests_per_minute"
DAY = "requests_per_day"
MONTH = "requests_per_month"


def _buckets(now: float) -> dict[str, str]:
    stamp = time.gmtime(now)
    return {
        MINUTE: time.strftime("%Y-%m-%dT%H:%M", stamp),
        DAY: time.strftime("%Y-%m-%d", stamp),
        MONTH: time.strftime("%Y-%m", stamp),
    }


def _read(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"providers": {}}
    if not isinstance(raw, dict) or not isinstance(raw.get("providers"), dict):
        return {"providers": {}}
    return raw


def _write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1, sort_keys=True)
    tmp.replace(path)


def _counter(entry: dict[str, Any], window: str, bucket: str) -> int:
    slot = entry.get(window)
    if not isinstance(slot, dict) or slot.get("bucket") != bucket:
        return 0
    try:
        return max(0, int(slot.get("count") or 0))
    except (TypeError, ValueError):
        return 0


def usage(provider: str, path: Path | None = None, now: float | None = None) -> dict[str, int]:
    target = Path(path) if path else DEFAULT_PATH
    stamp = time.time() if now is None else float(now)
    buckets = _buckets(stamp)
    data = _read(target)
    entry = (data.get("providers") or {}).get(str(provider)) or {}
    return {window: _counter(entry, window, buckets[window]) for window in (MINUTE, DAY, MONTH)}


def check_and_reserve(
    provider: str,
    caps: dict[str, int],
    path: Path | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Reserve one request slot, or refuse. Never increments on refusal."""
    target = Path(path) if path else DEFAULT_PATH
    stamp = time.time() if now is None else float(now)
    buckets = _buckets(stamp)
    name = str(provider or "").strip()
    if not name:
        return {"ok": False, "reason": "unknown_provider", "provider": ""}
    limits = {window: max(0, int(caps.get(window) or 0)) for window in (MINUTE, DAY, MONTH)}
    with _LOCK:
        data = _read(target)
        providers = data.setdefault("providers", {})
        entry = providers.setdefault(name, {})
        used = {window: _counter(entry, window, buckets[window]) for window in (MINUTE, DAY, MONTH)}
        for window in (MINUTE, DAY, MONTH):
            if limits[window] and used[window] >= limits[window]:
                return {
                    "ok": False,
                    "reason": f"{window}_cap",
                    "provider": name,
                    "used": used,
                    "limits": limits,
                    "upgrade_available": False,
                }
        for window in (MINUTE, DAY, MONTH):
            entry[window] = {"bucket": buckets[window], "count": used[window] + 1}
        entry["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(stamp))
        _write(target, data)
        return {
            "ok": True,
            "provider": name,
            "used": {window: used[window] + 1 for window in (MINUTE, DAY, MONTH)},
            "limits": limits,
            "upgrade_available": False,
        }


def remaining(provider: str, caps: dict[str, int], path: Path | None = None, now: float | None = None) -> dict[str, int]:
    used = usage(provider, path=path, now=now)
    out: dict[str, int] = {}
    for window in (MINUTE, DAY, MONTH):
        limit = max(0, int(caps.get(window) or 0))
        out[window] = max(0, limit - used[window]) if limit else 0
    return out


def reset(provider: str | None = None, path: Path | None = None) -> None:
    """Test helper: clear counters for one provider or all of them."""
    target = Path(path) if path else DEFAULT_PATH
    with _LOCK:
        data = _read(target)
        if provider is None:
            data["providers"] = {}
        else:
            (data.get("providers") or {}).pop(str(provider), None)
        _write(target, data)
