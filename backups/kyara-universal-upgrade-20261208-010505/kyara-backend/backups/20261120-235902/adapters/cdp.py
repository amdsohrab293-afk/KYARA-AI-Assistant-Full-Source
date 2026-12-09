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

    def __init__(self, ws_url: str, timeout: float = 10.0) -> None:
        import websocket

        self._id = 0
        self._ws = websocket.create_connection(ws_url, timeout=timeout)

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._id += 1
        message_id = self._id
        payload = {"id": message_id, "method": method, "params": params or {}}
        self._ws.send(json.dumps(payload))
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            raw = self._ws.recv()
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
        raise CDPError(f"{method} timed out")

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
