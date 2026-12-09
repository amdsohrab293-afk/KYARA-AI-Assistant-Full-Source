"""API Hub core regression: refusal order, caps, cache, redirects, envelopes."""

from __future__ import annotations

import copy
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api_hub_adapter as A  # noqa: E402
import api_hub_cache as K  # noqa: E402
import api_hub_catalog as C  # noqa: E402
import api_hub_core as core  # noqa: E402

_CHECKS: list[tuple[bool, str]] = []
PUBLIC = "93.184.216.34"
NOW = 1767225600.0


def check(name: str, ok: bool, detail: str = "") -> None:
    _CHECKS.append((bool(ok), name))
    print(("PASS" if ok else "FAIL"), name, detail)


def resolver(_host: str):
    return [PUBLIC]


def enabled_catalog(provider: str = "nominatim") -> dict:
    data = copy.deepcopy(C.load())
    data["providers"][provider]["enabled"] = True
    data["providers"][provider]["commercial_ok"] = True
    return data


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        usage_path = tmpdir / "usage.json"
        audit_path = tmpdir / "audit.jsonl"

        real = C.load()
        for key in real["providers"]:
            out = core.call(key, "search" if key == "nominatim" else "latest", {}, catalog=real, transport=A.MockTransport())
            check(f"{key} refused while disabled", out["ok"] is False and out["reason"] == "provider_disabled")

        blocked = copy.deepcopy(real)
        blocked["providers"]["open-meteo"]["enabled"] = True
        out = core.call("open-meteo", "forecast", {"latitude": 1, "longitude": 2}, catalog=blocked, transport=A.MockTransport(), resolver=resolver)
        check("commercial gate blocks open-meteo", out["ok"] is False and out["reason"] == "commercial_blocked")

        data = enabled_catalog()
        shared_cache = K.Cache()
        transport = A.MockTransport(A.Response(200, b'{"display_name":"Berlin"}', {"Content-Type": "application/json"}))
        out = core.call("nominatim", "search", {"q": "Berlin"}, catalog=data, transport=transport, resolver=resolver, usage_path=usage_path, audit_path=audit_path, cache=shared_cache, now=NOW)
        check("enabled provider returns ok", out["ok"] is True)
        check("transport called once", len(transport.calls) == 1)
        check("request is https", transport.calls[0].url.startswith("https://"))
        check("request pinned to validated ip", transport.calls[0].pinned_ip == PUBLIC)
        check("redirects disabled on request", transport.calls[0].allow_redirects is False)
        check("envelope marked untrusted", out["envelope"]["trust"] == "untrusted_external")
        check("block delimited", "<<<UNTRUSTED_EXTERNAL_DATA" in out["block"])
        check("result carries no tool call", "tool_calls" not in out and "tool_call" not in out)

        cached_out = core.call("nominatim", "search", {"q": "Berlin"}, catalog=data, transport=transport, resolver=resolver, usage_path=usage_path, audit_path=audit_path, cache=shared_cache, now=NOW)
        check("second call served from cache", cached_out["cached"] is True and len(transport.calls) == 1)

        check("unknown endpoint refused", core.call("nominatim", "nope", {}, catalog=data, transport=transport, resolver=resolver, usage_path=usage_path, audit_path=audit_path)["reason"] == "bad_request")
        check("unknown parameter refused", core.call("nominatim", "search", {"q": "x", "url": "http://evil"}, catalog=data, transport=transport, resolver=resolver, usage_path=usage_path, audit_path=audit_path)["reason"] == "bad_request")
        check("missing required refused", core.call("nominatim", "search", {}, catalog=data, transport=transport, resolver=resolver, usage_path=usage_path, audit_path=audit_path)["reason"] == "bad_request")
        countries = enabled_catalog("restcountries")
        check("path traversal refused", core.call("restcountries", "name", {"name": "../../etc/passwd"}, catalog=countries, transport=transport, resolver=resolver, usage_path=usage_path, audit_path=audit_path)["reason"] == "bad_request")
        check("out-of-range number refused", core.call("nominatim", "reverse", {"lat": 999, "lon": 0}, catalog=data, transport=transport, resolver=resolver, usage_path=usage_path, audit_path=audit_path)["reason"] == "bad_request")

        ssrf_out = core.call("nominatim", "search", {"q": "Berlin"}, catalog=data, transport=transport, resolver=lambda _h: ["10.0.0.5"], usage_path=usage_path, audit_path=audit_path, cache=K.Cache(), now=NOW)
        check("private dns blocked in core", ssrf_out["ok"] is False and ssrf_out["reason"] == "ssrf_blocked")

        cap_path = tmpdir / "cap.json"
        tight = copy.deepcopy(data)
        tight["providers"]["nominatim"]["caps"] = {"requests_per_minute": 1, "requests_per_day": 10, "requests_per_month": 10}
        core.call("nominatim", "search", {"q": "a"}, catalog=tight, transport=transport, resolver=resolver, usage_path=cap_path, audit_path=audit_path, cache=K.Cache(), now=NOW)
        capped = core.call("nominatim", "search", {"q": "b"}, catalog=tight, transport=transport, resolver=resolver, usage_path=cap_path, audit_path=audit_path, cache=K.Cache(), now=NOW)
        check("cap refuses second call", capped["ok"] is False and capped["reason"] == "cap_exceeded")

        redirect = A.MockTransport(A.Response(302, b"", {"Location": "http://169.254.169.254/"}))
        red = core.call("nominatim", "search", {"q": "x"}, catalog=data, transport=redirect, resolver=resolver, usage_path=usage_path, audit_path=audit_path, cache=K.Cache(), now=NOW)
        check("redirect refused", red["ok"] is False and red["reason"] == "redirect_blocked")
        check("redirect not followed", len(redirect.calls) == 1)

        live = core.call("nominatim", "search", {"q": "x"}, catalog=data, transport=A.RealTransport(), resolver=resolver, usage_path=usage_path, audit_path=audit_path, cache=K.Cache(), now=NOW)
        check("live transport refuses", live["ok"] is False and live["reason"] == "transport_disabled")

        big = A.MockTransport(A.Response(200, json.dumps({"blob": "x" * 20000}).encode(), {"Content-Type": "application/json"}))
        big_out = core.call("nominatim", "search", {"q": "big"}, catalog=data, transport=big, resolver=resolver, usage_path=usage_path, audit_path=audit_path, cache=K.Cache(), now=NOW)
        check("oversized body capped", big_out["envelope"]["bytes"] <= 8192)

        lines = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        check("audit written", len(lines) > 0)
        check("audit has no parameters", all("params" not in e and "arguments" not in e for e in lines))
        check("audit has no body", all("body" not in e and "data" not in e for e in lines))

        snap = core.snapshot(real)
        check("snapshot transport is mock", snap["transport"] == "mock" and snap["live_enabled"] is False)
        check("snapshot lists endpoints", all(p["endpoints"] for p in snap["providers"]))

    failed = [c for c in _CHECKS if not c[0]]
    print(f"\napi_hub_core: {len(_CHECKS) - len(failed)}/{len(_CHECKS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
