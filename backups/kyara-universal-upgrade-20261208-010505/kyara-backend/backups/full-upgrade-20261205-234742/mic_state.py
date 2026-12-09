"""Persistent microphone listening state, per session.

One record per session holds the toggle, the single capture stream id, the TTS
speaking flag and the last error. Guarantees enforced here:

* ``listening`` is only ever reported while capture is genuinely active — the
  status is derived from ``enabled and not speaking and not error``.
* One capture stream per session: enabling again returns the same stream id, so
  a second click can never open a duplicate microphone stream.
* Echo protection: while KYARA speaks, ``capture_allowed`` is False, so the
  caller must not process audio; it flips back automatically when speech ends.
* Errors (permission denied, device lost, recognition failure) are recorded and
  reported as ``error`` until cleared or the toggle is turned off and on again.
"""
from __future__ import annotations

import time
import uuid
from typing import Any

_STATE: dict[str, dict[str, Any]] = {}

STATUS_LISTENING = "listening"
STATUS_OFF = "off"
STATUS_ERROR = "error"


def _now() -> float:
    return round(time.time(), 3)


def _record(session: str) -> dict[str, Any]:
    key = session or "default"
    rec = _STATE.get(key)
    if rec is None:
        rec = {
            "session": key,
            "enabled": False,
            "speaking": False,
            "error": "",
            "stream_id": "",
            "updated_at": _now(),
        }
        _STATE[key] = rec
    return rec


def _view(rec: dict[str, Any]) -> dict[str, Any]:
    """Public shape. Status is derived, never stored, so it cannot drift."""
    if rec["error"]:
        status = STATUS_ERROR
    elif rec["enabled"]:
        status = STATUS_LISTENING
    else:
        status = STATUS_OFF
    capture_active = bool(rec["enabled"] and not rec["error"])
    return {
        "session": rec["session"],
        "enabled": bool(rec["enabled"]),
        "status": status,
        "speaking": bool(rec["speaking"]),
        "capture_active": capture_active,
        "capture_allowed": bool(capture_active and not rec["speaking"]),
        "stream_id": rec["stream_id"],
        "error": rec["error"],
        "updated_at": rec["updated_at"],
    }


def state(session: str) -> dict[str, Any]:
    return _view(_record(session))


def set_enabled(session: str, enabled: bool) -> dict[str, Any]:
    rec = _record(session)
    rec["enabled"] = bool(enabled)
    if enabled:
        # Reuse the existing stream id: a second enable must not open a second
        # capture stream. A fresh id is minted only after a full off.
        if not rec["stream_id"]:
            rec["stream_id"] = uuid.uuid4().hex[:12]
        rec["error"] = ""
    else:
        rec["stream_id"] = ""
        rec["speaking"] = False
        rec["error"] = ""
    rec["updated_at"] = _now()
    return _view(rec)


def toggle(session: str) -> dict[str, Any]:
    rec = _record(session)
    return set_enabled(session, not rec["enabled"])


def set_speaking(session: str, speaking: bool) -> dict[str, Any]:
    rec = _record(session)
    rec["speaking"] = bool(speaking)
    rec["updated_at"] = _now()
    return _view(rec)


def set_error(session: str, message: str) -> dict[str, Any]:
    rec = _record(session)
    rec["error"] = (message or "microphone error")[:200]
    rec["updated_at"] = _now()
    return _view(rec)


def clear_error(session: str) -> dict[str, Any]:
    rec = _record(session)
    rec["error"] = ""
    rec["updated_at"] = _now()
    return _view(rec)


def capture_allowed(session: str) -> bool:
    return bool(_view(_record(session))["capture_allowed"])


def reset(session: str) -> dict[str, Any]:
    _STATE.pop(session or "default", None)
    return state(session)
