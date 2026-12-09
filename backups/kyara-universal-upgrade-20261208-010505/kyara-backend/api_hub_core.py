"""API Hub core: the only entry point a caller should use.

Order of checks, all of which must pass before a transport is touched:

  1. provider exists in the catalog
  2. provider is enabled            (all are disabled in stage 1)
  3. commercial use is permitted    (Open-Meteo is blocked)
  4. endpoint is in the fixed registry
  5. parameters match the allowlist
  6. the assembled URL passes the SSRF guard, with DNS resolved and pinned
  7. a hard cap slot is reserved    (refusal never increments a counter)
  8. cache lookup
  9. transport send, redirects refused, body size capped
 10. envelope wrap, then an audit record with no parameters and no body

The result is data plus a delimited block. It is never a tool call.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import api_hub_adapter as adapter
import api_hub_cache as cache_mod
import api_hub_catalog as catalog_mod
import api_hub_endpoints as endpoints
import api_hub_ssrf as ssrf
import api_hub_untrusted as untrusted
import api_hub_usage as usage

DATA_DIR = Path(__file__).resolve().parent / "data"
AUDIT_PATH = Path(os.environ.get("KYARA_API_HUB_AUDIT") or (DATA_DIR / "api_hub_audit.jsonl"))

_MAX_REDIRECTS = 0


def _audit(record: dict[str, Any], path: Path | None = None) -> None:
    target = Path(path) if path else AUDIT_PATH
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _refuse(reason: str, provider: str, endpoint: str, **extra: Any) -> dict[str, Any]:
    out = {"ok": False, "reason": reason, "provider": provider, "endpoint": endpoint}
    out.update(extra)
    return out


def call(
    provider: str,
    endpoint: str,
    params: dict[str, Any] | None = None,
    *,
    catalog: dict[str, Any] | None = None,
    transport: Any | None = None,
    resolver: ssrf.Resolver | None = None,
    now: float | None = None,
    usage_path: Path | None = None,
    audit_path: Path | None = None,
    cache: cache_mod.Cache | None = None,
) -> dict[str, Any]:
    """Run one hub call. Returns a refusal dict or an envelope-bearing result."""
    name = str(provider or "").strip()
    ep = str(endpoint or "").strip()
    data = catalog if catalog is not None else catalog_mod.load()
    started = time.time()

    try:
        entry = catalog_mod.provider(data, name)
    except catalog_mod.CatalogError as exc:
        return _refuse("unknown_provider", name, ep, error=str(exc))

    if entry.get("enabled") is not True:
        return _refuse("provider_disabled", name, ep)
    if entry.get("commercial_ok") is not True:
        return _refuse("commercial_blocked", name, ep)

    try:
        spec = endpoints.endpoint(name, ep)
        clean = endpoints.validate_params(name, ep, params)
        path, query = endpoints.build_path(name, ep, clean)
    except endpoints.EndpointError as exc:
        return _refuse("bad_request", name, ep, error=str(exc))

    url = ssrf.build_url(entry.get("base_url") or "", path, query)
    try:
        target = ssrf.validate(url, catalog_mod.allowed_hosts(data, name), data, resolver=resolver)
    except ssrf.SsrfError as exc:
        _audit({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "provider": name, "endpoint": ep, "outcome": "ssrf_blocked"}, audit_path)
        return _refuse("ssrf_blocked", name, ep, error=str(exc))

    caps = catalog_mod.caps(data, name)
    reserved = usage.check_and_reserve(name, caps, path=usage_path, now=now)
    if not reserved.get("ok"):
        _audit({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "provider": name, "endpoint": ep, "outcome": "cap_exceeded"}, audit_path)
        return _refuse("cap_exceeded", name, ep, cap=reserved.get("reason"), used=reserved.get("used"), limits=reserved.get("limits"))

    store = cache if cache is not None else cache_mod.cache
    key = cache_mod.key(name, ep, clean)
    cached = store.get(key, now=now)
    if cached is not None:
        _audit({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "provider": name, "endpoint": ep, "outcome": "cache_hit"}, audit_path)
        return {"ok": True, "provider": name, "endpoint": ep, "cached": True, "status": 200, "envelope": cached, "block": untrusted.render_block(cached)}

    policy = catalog_mod.policy(data)
    request = adapter.build_request(
        target,
        spec.get("method") or "GET",
        timeout=float(policy.get("default_timeout_s") or 10),
        max_bytes=int(policy.get("max_response_bytes") or 8192),
    )
    sender = transport if transport is not None else adapter.RealTransport()
    try:
        response = sender.send(request)
    except adapter.HubDisabled as exc:
        return _refuse("transport_disabled", name, ep, error=str(exc))
    except Exception as exc:
        _audit({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "provider": name, "endpoint": ep, "outcome": "transport_error"}, audit_path)
        return _refuse("transport_error", name, ep, error=str(exc))

    if 300 <= int(response.status) < 400:
        _audit({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "provider": name, "endpoint": ep, "outcome": "redirect_blocked"}, audit_path)
        return _refuse("redirect_blocked", name, ep, status=int(response.status))

    body = response.body or b""
    limit = int(policy.get("max_response_bytes") or 8192)
    if len(body) > limit:
        body = body[:limit]
    try:
        parsed = json.loads(body.decode("utf-8", errors="replace")) if body else {}
    except json.JSONDecodeError:
        parsed = {"raw": body.decode("utf-8", errors="replace")[:limit]}

    envelope = untrusted.wrap(
        name,
        ep,
        parsed,
        status=int(response.status),
        content_type=response.content_type,
        max_bytes=limit,
    )
    if int(response.status) < 400:
        store.put(key, envelope, catalog_mod.cache_ttl(data, name), now=now)

    _audit(
        {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "provider": name,
            "endpoint": ep,
            "outcome": "ok" if int(response.status) < 400 else "http_error",
            "status": int(response.status),
            "bytes": envelope.get("bytes"),
            "latency_ms": int((time.time() - started) * 1000),
        },
        audit_path,
    )
    return {
        "ok": int(response.status) < 400,
        "provider": name,
        "endpoint": ep,
        "cached": False,
        "status": int(response.status),
        "envelope": envelope,
        "block": untrusted.render_block(envelope),
    }


def usage_snapshot(catalog: dict[str, Any] | None = None) -> dict[str, Any]:
    """Per-provider counters and remaining quota. No parameters, no bodies."""
    data = catalog if catalog is not None else catalog_mod.load()
    out: dict[str, Any] = {}
    for key in (data.get("providers") or {}):
        caps = catalog_mod.caps(data, key)
        out[key] = {
            "used": usage.usage(key),
            "remaining": usage.remaining(key, caps),
            "limits": caps,
        }
    return out


def recent_audit(limit: int = 50, path: Path | None = None) -> list[dict[str, Any]]:
    target = Path(path) if path else AUDIT_PATH
    try:
        lines = target.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in lines[-max(1, int(limit)):]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def status(catalog: dict[str, Any] | None = None) -> dict[str, Any]:
    """Everything the panel needs in one payload."""
    data = catalog if catalog is not None else catalog_mod.load()
    snap = snapshot(data)
    snap["usage"] = usage_snapshot(data)
    snap["audit"] = recent_audit(20)
    snap["cache"] = cache_mod.cache.stats()
    return snap


def snapshot(catalog: dict[str, Any] | None = None) -> dict[str, Any]:
    data = catalog if catalog is not None else catalog_mod.load()
    snap = catalog_mod.snapshot(data)
    for item in snap["providers"]:
        item["endpoints"] = endpoints.names(item["id"])
        item["remaining"] = usage.remaining(item["id"], item["caps"])
    snap["transport"] = "mock"
    snap["live_enabled"] = False
    return snap
