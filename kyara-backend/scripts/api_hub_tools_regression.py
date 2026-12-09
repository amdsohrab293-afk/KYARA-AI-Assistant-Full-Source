"""API Hub tool regression: registration, levels, refusals, no URL argument."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import permissions as P  # noqa: E402
import policy  # noqa: E402
import tools  # noqa: E402

_CHECKS: list[tuple[bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _CHECKS.append((bool(ok), name))
    print(("PASS" if ok else "FAIL"), name, detail)


def run(name: str, arguments: dict) -> dict:
    result = asyncio.run(tools.execute(name, arguments))
    try:
        return json.loads(result.content)
    except json.JSONDecodeError:
        return {"ok": False, "error": result.content[:200]}


def main() -> int:
    check("pc_api_list registered", tools.get("pc_api_list") is not None)
    check("pc_api_call registered", tools.get("pc_api_call") is not None)
    check("registry has 77 tools", len(tools.REGISTRY) == 77, str(len(tools.REGISTRY)))

    check("pc_api_list is read-only", policy.classify("pc_api_list") == policy.READ_ONLY)
    check("pc_api_list level 1", P.decide("pc_api_list")["level"] == 1)
    check("pc_api_list automatic", P.decide("pc_api_list")["automatic"] is True)
    check("pc_api_call level 3", P.decide("pc_api_call")["level"] == 3)
    check("pc_api_call automatic", P.decide("pc_api_call")["automatic"] is True)
    check("pc_api_call no approval", policy.requires_approval(policy.classify("pc_api_call")) is False)

    listed = run("pc_api_list", {})
    check("list returns ok", listed.get("ok") is not False)
    check("list has four providers", listed.get("provider_count") == 4)
    check("list reports zero enabled", listed.get("enabled_count") == 0)
    check("list marks open-meteo blocked", listed.get("commercial_blocked") == ["open-meteo"])
    check("list transport is mock", listed.get("transport") == "mock")
    check("list live disabled", listed.get("live_enabled") is False)

    refused = run("pc_api_call", {"provider": "frankfurter", "endpoint": "latest", "params": {}})
    check("disabled provider refused", refused.get("ok") is False and refused.get("reason") == "provider_disabled")

    unknown = run("pc_api_call", {"provider": "nope", "endpoint": "latest"})
    check("unknown provider refused", unknown.get("ok") is False and unknown.get("reason") == "unknown_provider")

    url_arg = run("pc_api_call", {"provider": "frankfurter", "endpoint": "latest", "url": "https://evil.example.com"})
    check("url argument rejected", url_arg.get("ok") is False)

    missing = run("pc_api_call", {"provider": "frankfurter"})
    check("missing endpoint rejected", missing.get("ok") is False)

    failed = [c for c in _CHECKS if not c[0]]
    print(f"\napi_hub_tools: {len(_CHECKS) - len(failed)}/{len(_CHECKS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
