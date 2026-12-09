"""Read-only access to the API Hub provider catalog.

The catalog is the single source of truth for which providers exist, which
hosts may be contacted, what the hard caps are and whether commercial use is
allowed. Nothing here mutates the file: enabling a provider is a deliberate,
separate act that Stage 1 does not implement.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent / "data"
CATALOG_PATH = DATA_DIR / "api_catalog.json"


class CatalogError(ValueError):
    """Raised when the catalog is missing, malformed or names an unknown provider."""


def load(path: Path | str | None = None) -> dict[str, Any]:
    target = Path(path) if path else CATALOG_PATH
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CatalogError(f"catalog unreadable: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise CatalogError(f"catalog is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise CatalogError("catalog root must be an object")
    if raw.get("schema_version") != 1:
        raise CatalogError("unsupported catalog schema")
    providers = raw.get("providers")
    if not isinstance(providers, dict) or not providers:
        raise CatalogError("catalog has no providers")
    return raw


def provider(catalog: dict[str, Any], name: str) -> dict[str, Any]:
    key = str(name or "").strip()
    entry = (catalog.get("providers") or {}).get(key)
    if not isinstance(entry, dict):
        raise CatalogError(f"unknown provider {key!r}")
    return entry


def allowed_hosts(catalog: dict[str, Any], name: str) -> tuple[str, ...]:
    hosts = provider(catalog, name).get("allowed_hosts") or []
    return tuple(str(h).strip().lower() for h in hosts if str(h).strip())


def caps(catalog: dict[str, Any], name: str) -> dict[str, int]:
    raw = provider(catalog, name).get("caps") or {}
    out: dict[str, int] = {}
    for key in ("requests_per_minute", "requests_per_day", "requests_per_month"):
        try:
            out[key] = int(raw[key])
        except (KeyError, TypeError, ValueError):
            out[key] = 0
    return out


def cache_ttl(catalog: dict[str, Any], name: str) -> int:
    try:
        return max(0, int(provider(catalog, name).get("cache_ttl_s") or 0))
    except (TypeError, ValueError):
        return 0


def enabled(catalog: dict[str, Any], name: str) -> bool:
    return provider(catalog, name).get("enabled") is True


def commercial_ok(catalog: dict[str, Any], name: str) -> bool:
    return provider(catalog, name).get("commercial_ok") is True


def policy(catalog: dict[str, Any]) -> dict[str, Any]:
    return dict(catalog.get("policy") or {})


def ssrf(catalog: dict[str, Any]) -> dict[str, Any]:
    return dict(catalog.get("ssrf") or {})


def privacy(catalog: dict[str, Any]) -> dict[str, Any]:
    return dict(catalog.get("privacy") or {})


def snapshot(catalog: dict[str, Any] | None = None) -> dict[str, Any]:
    """Inspectable hub state. Never includes credential values."""
    data = catalog if catalog is not None else load()
    providers = []
    for key, entry in (data.get("providers") or {}).items():
        providers.append(
            {
                "id": key,
                "name": entry.get("name") or key,
                "tier": entry.get("tier"),
                "enabled": entry.get("enabled") is True,
                "commercial_ok": entry.get("commercial_ok") is True,
                "commercial_note": entry.get("commercial_note") or "",
                "base_url": entry.get("base_url") or "",
                "allowed_hosts": list(entry.get("allowed_hosts") or []),
                "auth": entry.get("auth") or "none",
                "attribution_required": entry.get("attribution_required") is True,
                "attribution_text": entry.get("attribution_text") or "",
                "caps": caps(data, key),
                "cache_ttl_s": cache_ttl(data, key),
                "usefulness": entry.get("usefulness") or "",
            }
        )
    providers.sort(key=lambda p: str(p["id"]))
    return {
        "schema_version": data.get("schema_version"),
        "generated": data.get("generated"),
        "providers": providers,
        "provider_count": len(providers),
        "enabled_count": sum(1 for p in providers if p["enabled"]),
        "commercial_blocked": sorted(p["id"] for p in providers if not p["commercial_ok"]),
        "policy": policy(data),
        "ssrf": ssrf(data),
        "privacy": privacy(data),
        "excluded": list(data.get("excluded") or []),
    }
