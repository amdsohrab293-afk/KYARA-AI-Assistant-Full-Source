"""API Hub catalog regression: schema, disabled state, commercial gate."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api_hub_catalog as C  # noqa: E402

_CHECKS: list[tuple[bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _CHECKS.append((bool(ok), name))
    print(("PASS" if ok else "FAIL"), name, detail)


def main() -> int:
    raw = C.CATALOG_PATH.read_text(encoding="utf-8")
    catalog = C.load()

    check("schema version 1", catalog.get("schema_version") == 1)
    check("four providers", len(catalog["providers"]) == 4)
    check("all providers disabled", all(C.enabled(catalog, k) is False for k in catalog["providers"]))
    check("all tier 1", all(v.get("tier") == 1 for v in catalog["providers"].values()))
    check("open-meteo commercially blocked", C.commercial_ok(catalog, "open-meteo") is False)
    check("three commercially usable", sorted(k for k in catalog["providers"] if C.commercial_ok(catalog, k)) == ["frankfurter", "nominatim", "restcountries"])

    for key in catalog["providers"]:
        caps = C.caps(catalog, key)
        check(f"{key} caps positive", all(caps[w] > 0 for w in ("requests_per_minute", "requests_per_day", "requests_per_month")))
        check(f"{key} single allowed host", len(C.allowed_hosts(catalog, key)) == 1)
        check(f"{key} cache ttl set", C.cache_ttl(catalog, key) > 0)

    check("unknown provider rejected", _raises(lambda: C.provider(catalog, "nope")))
    check("empty provider rejected", _raises(lambda: C.provider(catalog, "")))

    snap = C.snapshot(catalog)
    check("snapshot counts providers", snap["provider_count"] == 4)
    check("snapshot reports zero enabled", snap["enabled_count"] == 0)
    check("snapshot lists commercial block", snap["commercial_blocked"] == ["open-meteo"])
    check("snapshot carries ssrf policy", snap["ssrf"].get("mode") == "strict_allowlist")
    check("snapshot carries privacy flags", all(v is False for k, v in snap["privacy"].items() if k != "note"))
    check("snapshot has no credential values", not re.search(r"(sk-[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_\-]{20,})", json.dumps(snap)))
    check("snapshot exposes no secrets", all("credential_ref" not in p for p in snap["providers"]))

    check("malformed catalog rejected", _raises(lambda: C.load(_tmp_bad("{"))))
    check("wrong schema rejected", _raises(lambda: C.load(_tmp_bad('{"schema_version": 9, "providers": {"a": {}}}'))))
    check("empty providers rejected", _raises(lambda: C.load(_tmp_bad('{"schema_version": 1, "providers": {}}'))))

    failed = [c for c in _CHECKS if not c[0]]
    print(f"\napi_hub_catalog: {len(_CHECKS) - len(failed)}/{len(_CHECKS)} checks passed")
    return 1 if failed else 0


def _raises(fn) -> bool:
    try:
        fn()
    except C.CatalogError:
        return True
    return False


def _tmp_bad(text: str) -> Path:
    import tempfile

    handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    handle.write(text)
    handle.close()
    return Path(handle.name)


if __name__ == "__main__":
    sys.exit(main())
