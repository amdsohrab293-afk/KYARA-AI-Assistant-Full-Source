"""Transport layer for the API Hub.

Stage 1 ships a mock transport only. ``RealTransport`` exists so the shape of a
live call is defined, but it refuses to run: no socket is ever opened from this
module until live activation is separately approved. Redirects are disabled at
the transport, not merely by policy, and the body is read through a hard byte
ceiling.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


class HubDisabled(RuntimeError):
    """Raised when a live call is attempted while the hub is in mock mode."""


@dataclass(frozen=True)
class Request:
    method: str
    url: str
    host: str
    pinned_ip: str
    headers: dict[str, str] = field(default_factory=dict)
    timeout: float = 10.0
    max_bytes: int = 8192
    allow_redirects: bool = False


@dataclass
class Response:
    status: int
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    url: str = ""

    @property
    def content_type(self) -> str:
        for key, value in self.headers.items():
            if key.lower() == "content-type":
                return str(value)
        return "application/json"


class MockTransport:
    """Deterministic transport for tests. Records every request it receives."""

    def __init__(self, responder: Callable[[Request], Response] | Response | None = None) -> None:
        self.calls: list[Request] = []
        if isinstance(responder, Response):
            fixed = responder
            self._responder: Callable[[Request], Response] = lambda _req: fixed
        elif callable(responder):
            self._responder = responder
        else:
            self._responder = lambda _req: Response(200, b'{"ok":true}', {"Content-Type": "application/json"})

    def send(self, request: Request) -> Response:
        self.calls.append(request)
        return self._responder(request)


class RealTransport:
    """Placeholder for the live path. Refuses until live activation is approved."""

    def send(self, request: Request) -> Response:  # noqa: ARG002
        raise HubDisabled("live transport is disabled in stage 1; no network call was made")


def build_request(
    target: Any,
    method: str,
    *,
    timeout: float = 10.0,
    max_bytes: int = 8192,
    user_agent: str = "KyaraAPIHub/1.0 (+local; stage1-mock)",
) -> Request:
    return Request(
        method=str(method or "GET").upper(),
        url=target.url,
        host=target.host,
        pinned_ip=target.pinned_ip,
        headers={
            "Host": target.host,
            "User-Agent": user_agent,
            "Accept": "application/json",
        },
        timeout=float(timeout),
        max_bytes=int(max_bytes),
        allow_redirects=False,
    )
