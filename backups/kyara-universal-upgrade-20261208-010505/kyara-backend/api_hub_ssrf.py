"""SSRF guard for the API Hub.

The model never supplies a URL. A caller names a provider and an endpoint, and
this module assembles the URL from the catalog's ``base_url`` plus a fixed
template, then proves the target is safe before any transport sees it:

* HTTPS only, port 443 only, no fragment, no userinfo;
* the host must be one of the provider's ``allowed_hosts`` entries, compared
  after canonicalisation so trailing dots, percent-encoding, IDN lookalikes and
  numeric IP spellings cannot slip past the allowlist;
* every address the host resolves to is checked against the blocked CIDRs and
  the cloud metadata hosts, and the validated address is pinned so a second
  resolution cannot rebind the connection.

``resolver`` is injectable so the regression suite can simulate hostile DNS
without touching the network.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from typing import Any, Callable, Iterable
from urllib.parse import urlencode, urlsplit

Resolver = Callable[[str], Iterable[str]]

_LABEL = re.compile(r"^[a-z0-9]([a-z0-9\-]{0,61}[a-z0-9])?$")
_FORBIDDEN_HOST_CHARS = set("@/%\\?#[]:;'\"<>{}|^` \t\r\n")


class SsrfError(ValueError):
    """Raised when a target fails any layer of the outbound guard."""


@dataclass(frozen=True)
class Target:
    url: str
    host: str
    port: int
    pinned_ip: str
    scheme: str


def _blocked_networks(catalog: dict[str, Any]) -> list[ipaddress._BaseNetwork]:
    nets: list[ipaddress._BaseNetwork] = []
    for raw in (catalog.get("ssrf") or {}).get("blocked_cidrs") or []:
        try:
            nets.append(ipaddress.ip_network(str(raw), strict=False))
        except ValueError:
            continue
    return nets


def canonical_host(raw: str) -> str:
    """Lower-case, ASCII, allowlist-comparable host. Rejects every trick form."""
    host = str(raw or "").strip()
    if not host:
        raise SsrfError("empty host")
    if host.endswith("."):
        raise SsrfError("trailing dot in host")
    if "%" in host:
        raise SsrfError("percent-encoding in host")
    if any(ch in _FORBIDDEN_HOST_CHARS for ch in host):
        raise SsrfError("forbidden character in host")
    if not host.isascii():
        raise SsrfError("non-ASCII host")
    host = host.lower()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise SsrfError("IP literal is not an allowed host")
    labels = host.split(".")
    if len(labels) < 2:
        raise SsrfError("host is not fully qualified")
    for label in labels:
        if not _LABEL.match(label):
            raise SsrfError("malformed host label")
    return host


def check_host_suffix(host: str, catalog: dict[str, Any]) -> None:
    for suffix in (catalog.get("ssrf") or {}).get("blocked_host_suffixes") or []:
        tail = str(suffix).strip().lower()
        if not tail:
            continue
        if host == tail.lstrip(".") or host.endswith(tail):
            raise SsrfError(f"blocked host suffix {tail}")


def check_address(address: str, catalog: dict[str, Any]) -> str:
    try:
        ip = ipaddress.ip_address(str(address).split("%")[0])
    except ValueError as exc:
        raise SsrfError(f"unparsable address {address!r}") from exc
    for net in _blocked_networks(catalog):
        if ip.version == net.version and ip in net:
            raise SsrfError(f"address {ip} is in blocked range {net}")
    if ip.is_private or ip.is_loopback or ip.is_link_local:
        raise SsrfError(f"address {ip} is private, loopback or link-local")
    if ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        raise SsrfError(f"address {ip} is multicast, reserved or unspecified")
    return str(ip)


def check_metadata_host(host: str, catalog: dict[str, Any]) -> None:
    blocked = {str(h).strip().lower() for h in (catalog.get("ssrf") or {}).get("blocked_metadata_hosts") or []}
    if host in blocked:
        raise SsrfError(f"{host} is a cloud metadata endpoint")


def default_resolver(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    out: list[str] = []
    for info in infos:
        addr = info[4][0]
        if addr not in out:
            out.append(addr)
    return out


def resolve_and_check(host: str, catalog: dict[str, Any], resolver: Resolver | None = None) -> str:
    """Resolve, validate every address, return the pinned address."""
    resolve = resolver or default_resolver
    try:
        addresses = list(resolve(host))
    except SsrfError:
        raise
    except Exception as exc:
        raise SsrfError(f"DNS resolution failed for {host}: {exc}") from exc
    if not addresses:
        raise SsrfError(f"{host} resolved to no addresses")
    checked = [check_address(addr, catalog) for addr in addresses]
    return checked[0]


def build_url(base_url: str, path: str, query: dict[str, Any] | None = None) -> str:
    base = str(base_url or "").rstrip("/")
    suffix = "/" + str(path or "").lstrip("/")
    url = base + suffix
    if query:
        url = url + "?" + urlencode(sorted(query.items()), doseq=False)
    return url


def validate(
    url: str,
    allowed_hosts: Iterable[str],
    catalog: dict[str, Any],
    resolver: Resolver | None = None,
) -> Target:
    """Full guard for one assembled URL. Raises ``SsrfError`` on any failure."""
    parts = urlsplit(str(url or ""))
    if parts.scheme.lower() != "https":
        raise SsrfError("only https is allowed")
    if parts.fragment:
        raise SsrfError("fragment is not allowed")
    if parts.username or parts.password or "@" in (parts.netloc or ""):
        raise SsrfError("userinfo is not allowed")
    try:
        port = parts.port
    except ValueError as exc:
        raise SsrfError("invalid port") from exc
    if port not in (None, 443):
        raise SsrfError("only port 443 is allowed")
    host = canonical_host(parts.hostname or "")
    check_host_suffix(host, catalog)
    check_metadata_host(host, catalog)
    allowed = {str(h).strip().lower() for h in allowed_hosts}
    if host not in allowed:
        raise SsrfError(f"{host} is not in the provider allowlist")
    pinned = resolve_and_check(host, catalog, resolver)
    return Target(url=str(url), host=host, port=443, pinned_ip=pinned, scheme="https")
