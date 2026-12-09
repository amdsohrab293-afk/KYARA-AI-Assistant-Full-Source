from __future__ import annotations

import json
import time
import urllib.request
from typing import Any

DEFAULT_PORT = 9222


class CDPError(RuntimeError):
    pass


def _targets(port: int = DEFAULT_PORT, timeout: float = 4.0) -> list[dict[str, Any]]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as exc:
        raise CDPError(f"no debugging endpoint on {port}: {exc}") from exc
    return data if isinstance(data, list) else []


def find_page(match: str = "youtube", port: int = DEFAULT_PORT) -> dict[str, Any] | None:
    needle = match.lower()
    for target in _targets(port):
        if target.get("type") != "page":
            continue
        url = (target.get("url") or "").lower()
        title = (target.get("title") or "").lower()
        if needle in url or needle in title:
            return target
    return None


class Session:
    """One CDP websocket session against a single page target."""

    def __init__(self, ws_url: str, timeout: float = 15.0) -> None:
        import websocket

        self._id = 0
        self._ws = websocket.create_connection(ws_url, timeout=timeout)

    def call(
        self, method: str, params: dict[str, Any] | None = None, timeout: float = 15.0
    ) -> dict[str, Any]:
        self._id += 1
        message_id = self._id
        payload = {"id": message_id, "method": method, "params": params or {}}
        try:
            self._ws.send(json.dumps(payload))
        except Exception as exc:
            raise CDPError(f"{method} could not be sent: {type(exc).__name__}: {exc}") from exc
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                raw = self._ws.recv()
            except Exception as exc:
                # A socket recv timeout is not fatal while the deadline holds:
                # a busy tab or a second CDP client can delay the response.
                if "timed out" in str(exc) and time.monotonic() < deadline:
                    continue
                raise CDPError(f"{method} lost the websocket: {type(exc).__name__}: {exc}") from exc
            if not raw:
                continue
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if data.get("id") != message_id:
                continue
            if "error" in data:
                raise CDPError(str(data["error"].get("message") or data["error"]))
            return data.get("result") or {}
        raise CDPError(f"{method} timed out after {timeout:.0f}s")

    def eval(self, expression: str, user_gesture: bool = False) -> Any:
        params: dict[str, Any] = {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": True,
        }
        if user_gesture:
            params["userGesture"] = True
        result = self.call("Runtime.evaluate", params)
        if result.get("exceptionDetails"):
            detail = result["exceptionDetails"]
            raise CDPError(str(detail.get("text") or detail))
        return (result.get("result") or {}).get("value")

    def close(self) -> None:
        try:
            self._ws.close()
        except Exception:
            pass

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()


def open_session(match: str = "youtube", port: int = DEFAULT_PORT) -> Session:
    target = find_page(match, port)
    if target is None:
        raise CDPError(f"no page matching {match!r} on port {port}")
    ws_url = target.get("webSocketDebuggerUrl")
    if not ws_url:
        raise CDPError("target has no websocket url")
    return Session(ws_url)


def version(port: int = DEFAULT_PORT, timeout: float = 4.0) -> dict[str, Any]:
    """Browser-level identity for whatever is listening on ``port``."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as exc:
        raise CDPError(f"no debugging endpoint on {port}: {exc}") from exc
    return data if isinstance(data, dict) else {}


def pages(port: int = DEFAULT_PORT) -> list[dict[str, Any]]:
    return [t for t in _targets(port) if t.get("type") == "page"]


class BrowserSession:
    """Browser-level CDP session: tab management and target listing."""

    def __init__(self, ws_url: str, timeout: float = 10.0) -> None:
        import websocket

        self._id = 0
        self._ws = websocket.create_connection(ws_url, timeout=timeout)

    call = Session.call
    close = Session.close

    def __enter__(self) -> "BrowserSession":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def targets(self) -> list[dict[str, Any]]:
        result = self.call("Target.getTargets")
        return [
            t
            for t in (result.get("targetInfos") or [])
            if t.get("type") == "page"
        ]

    def new_tab(self, url: str = "about:blank") -> dict[str, Any]:
        return self.call("Target.createTarget", {"url": url})

    def close_tab(self, target_id: str) -> dict[str, Any]:
        return self.call("Target.closeTarget", {"targetId": target_id})

    def activate_tab(self, target_id: str) -> dict[str, Any]:
        return self.call("Target.activateTarget", {"targetId": target_id})


def open_browser_session(port: int = DEFAULT_PORT) -> BrowserSession:
    info = version(port)
    ws_url = info.get("webSocketDebuggerUrl")
    if not ws_url:
        raise CDPError(f"port {port} exposes no browser websocket")
    return BrowserSession(ws_url)


def page_session(target_id: str, port: int = DEFAULT_PORT) -> Session:
    for target in pages(port):
        if target.get("id") == target_id:
            ws_url = target.get("webSocketDebuggerUrl")
            if not ws_url:
                raise CDPError("target has no websocket url")
            return Session(ws_url)
    raise CDPError(f"no page target {target_id!r} on port {port}")
