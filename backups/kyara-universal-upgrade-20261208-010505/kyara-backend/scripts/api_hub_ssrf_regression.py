"""API Hub SSRF regression: allowlist, canonicalisation, DNS and pinning."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api_hub_catalog as C  # noqa: E402
import api_hub_ssrf as S  # noqa: E402

_CHECKS: list[tuple[bool, str]] = []
PUBLIC = "93.184.216.34"


def check(name: str, ok: bool, detail: str = "") -> None:
    _CHECKS.append((bool(ok), name))
    print(("PASS" if ok else "FAIL"), name, detail)


def resolver_for(*addresses: str):
    return lambda _host: list(addresses)


def blocked(url: str, hosts, catalog, resolver=None) -> bool:
    try:
        S.validate(url, hosts, catalog, resolver=resolver or resolver_for(PUBLIC))
    except S.SsrfError:
        return True
    return False


def main() -> int:
    catalog = C.load()
    hosts = C.allowed_hosts(catalog, "nominatim")
    base = "https://nominatim.openstreetmap.org/search?q=berlin"

    check("https allowed", S.validate(base, hosts, catalog, resolver_for(PUBLIC)).host == "nominatim.openstreetmap.org")
    check("pinned address returned", S.validate(base, hosts, catalog, resolver_for(PUBLIC)).pinned_ip == PUBLIC)
    check("http rejected", blocked("http://nominatim.openstreetmap.org/search", hosts, catalog))
    check("non-443 port rejected", blocked("https://nominatim.openstreetmap.org:8443/search", hosts, catalog))
    check("userinfo rejected", blocked("https://user:pw@nominatim.openstreetmap.org/search", hosts, catalog))
    check("fragment rejected", blocked(base + "#frag", hosts, catalog))
    check("trailing dot rejected", blocked("https://nominatim.openstreetmap.org./search", hosts, catalog))
    check("percent-encoding rejected", blocked("https://nominatim%2eopenstreetmap.org/search", hosts, catalog))
    check("ip literal rejected", blocked("https://93.184.216.34/search", hosts, catalog))
    check("decimal ip rejected", blocked("https://2130706433/search", hosts, catalog))
    check("hex ip rejected", blocked("https://0x7f.0.0.1/search", hosts, catalog))
    check("ipv6 literal rejected", blocked("https://[::1]/search", hosts, catalog))
    check("non-allowlisted host rejected", blocked("https://evil.example.com/search", hosts, catalog))
    check("localhost rejected", blocked("https://localhost/search", hosts, catalog))
    check("dot-local rejected", blocked("https://printer.local/search", hosts, catalog))
    check("dot-internal rejected", blocked("https://metadata.google.internal/search", hosts, catalog))
    check("metadata ip rejected", blocked("https://169.254.169.254/latest/meta-data", hosts, catalog))

    for label, addr in (
        ("loopback", "127.0.0.1"),
        ("private 10/8", "10.0.0.5"),
        ("private 192.168/16", "192.168.1.10"),
        ("private 172.16/12", "172.16.0.9"),
        ("link-local", "169.254.169.254"),
        ("cgnat", "100.64.0.1"),
        ("ipv6 loopback", "::1"),
        ("ipv6 ula", "fc00::1"),
        ("ipv6 link-local", "fe80::1"),
        ("unspecified", "0.0.0.0"),
    ):
        check(f"dns {label} rejected", blocked(base, hosts, catalog, resolver_for(addr)))

    check("mixed public+private rejected", blocked(base, hosts, catalog, resolver_for(PUBLIC, "10.0.0.5")))
    check("empty dns answer rejected", blocked(base, hosts, catalog, resolver_for()))
    check("dns failure rejected", blocked(base, hosts, catalog, lambda _h: (_ for _ in ()).throw(OSError("nxdomain"))))

    check("build_url joins base and path", S.build_url("https://api.frankfurter.app", "/latest", {"base": "EUR"}) == "https://api.frankfurter.app/latest?base=EUR")
    check("build_url tolerates trailing slash", S.build_url("https://api.frankfurter.app/", "latest") == "https://api.frankfurter.app/latest")

    failed = [c for c in _CHECKS if not c[0]]
    print(f"\napi_hub_ssrf: {len(_CHECKS) - len(failed)}/{len(_CHECKS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
