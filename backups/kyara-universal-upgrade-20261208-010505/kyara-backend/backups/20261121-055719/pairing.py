from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from config import settings

LINK_RE = re.compile(r"https?://127\.0\.0\.1:\d+/auth\?state=[A-Za-z0-9_-]+")
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
START_MARK = "Paste the following into your remote machine --->"
END_MARK = "<---End paste"
TERMINAL = {"completed", "expired", "failed", "cancelled"}
CREATE_NO_WINDOW = 0x08000000
PROTECTED_PIDS = {7368, 8804, 17660, 7516, 7800}
POWERSHELL = "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"

_SESSIONS: dict[str, dict[str, Any]] = {}
_LOCK = asyncio.Lock()


def _skill_scripts() -> Path:
    return settings.cloud_skill.parent


def rclone_binary() -> str | None:
    if settings.rclone_bin and Path(settings.rclone_bin).is_file():
        return settings.rclone_bin
    scripts = _skill_scripts()
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    try:
        from cloudwin import rclone as rclone_module
    except Exception:
        return None
    return rclone_module.resolve_binary()


def _config_path() -> Path:
    if settings.rclone_config:
        return Path(settings.rclone_config).expanduser()
    appdata = os.environ.get("APPDATA", "").strip()
    base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return base / "rclone" / "rclone.conf"


def _token_from(text: str) -> str | None:
    if not text:
        return None
    start = text.find(START_MARK)
    if start < 0:
        return None
    body = text[start + len(START_MARK):]
    end = body.find(END_MARK)
    if end >= 0:
        body = body[:end]
    return _valid_token(body)


def _valid_token(text: str) -> str | None:
    candidate = (text or "").strip()
    if not candidate:
        return None
    try:
        data = json.loads(candidate)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or not data.get("access_token"):
        return None
    return candidate


async def _kill(session: dict[str, Any]) -> None:
    proc = session.get("proc")
    if proc is None:
        return
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=10)
        except (asyncio.TimeoutError, ProcessLookupError):
            pass
    session["proc"] = None


async def _reader(session: dict[str, Any]) -> None:
    proc = session.get("proc")
    if proc is None or proc.stderr is None:
        return
    buffer: list[str] = []
    try:
        while True:
            raw = await proc.stderr.readline()
            if not raw:
                break
            line = raw.decode("utf-8", "replace")
            buffer.append(line)
            if not session["link"]:
                match = LINK_RE.search(line)
                if match:
                    session["link"] = match.group(0)
                    session["link_event"].set()
            token = _token_from("".join(buffer))
            if token and not session["token"]:
                session["token"] = token
                if session["state"] == "pending":
                    session["state"] = "authorized"
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        session["error"] = f"reader failed: {type(exc).__name__}: {exc}"
    finally:
        if not session["link_event"].is_set():
            session["link_event"].set()


async def _reaper(session: dict[str, Any]) -> None:
    delay = max(0.0, session["deadline"] - time.time())
    try:
        await asyncio.sleep(delay)
    except asyncio.CancelledError:
        raise
    if session["state"] in TERMINAL:
        return
    session["state"] = "expired"
    session["error"] = "the pairing window expired"
    await _kill(session)


def _prune() -> None:
    cutoff = time.time() - 3600
    for session_id in [
        key
        for key, value in _SESSIONS.items()
        if value["state"] in TERMINAL and value["started"] < cutoff
    ]:
        _SESSIONS.pop(session_id, None)


async def start(name: str, kind: str = "drive") -> dict[str, Any]:
    clean = (name or "").strip()
    if not clean or clean.endswith(":") or not NAME_RE.match(clean):
        return {
            "ok": False,
            "status": 400,
            "error": "remote name may only contain letters, digits, underscore, dot and dash",
        }
    binary = rclone_binary()
    if binary is None:
        return {
            "ok": False,
            "status": 400,
            "error": "rclone binary not found; install rclone or set KYARA_RCLONE_BIN",
        }
    async with _LOCK:
        _prune()
        for existing in _SESSIONS.values():
            if existing["state"] == "pending":
                return {
                    "ok": False,
                    "status": 409,
                    "error": "a pairing session is already pending; finish or cancel it first",
                    "session": existing["id"],
                }
        session_id = uuid.uuid4().hex[:12]
        now = time.time()
        session: dict[str, Any] = {
            "id": session_id,
            "name": clean,
            "type": kind or "drive",
            "state": "pending",
            "link": "",
            "started": now,
            "deadline": now + max(30, settings.pair_timeout),
            "proc": None,
            "token": None,
            "error": "",
            "task": None,
            "reaper": None,
            "link_event": asyncio.Event(),
        }
        _SESSIONS[session_id] = session
    command = [
        binary,
        "--config",
        str(_config_path()),
        "authorize",
        session["type"],
        "--auth-no-open-browser",
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except OSError as exc:
        async with _LOCK:
            _SESSIONS.pop(session_id, None)
        return {"ok": False, "status": 400, "error": f"rclone could not start: {exc}"}
    session["proc"] = proc
    session["task"] = asyncio.create_task(_reader(session))
    session["reaper"] = asyncio.create_task(_reaper(session))
    try:
        await asyncio.wait_for(session["link_event"].wait(), timeout=15)
    except asyncio.TimeoutError:
        await _kill(session)
        async with _LOCK:
            _SESSIONS.pop(session_id, None)
        return {"ok": False, "status": 400, "error": "rclone authorize did not print a login link"}
    if not session["link"]:
        await _kill(session)
        async with _LOCK:
            _SESSIONS.pop(session_id, None)
        return {"ok": False, "status": 400, "error": "rclone authorize did not print a login link"}
    return {
        "ok": True,
        "session": session_id,
        "link": session["link"],
        "expires_in": int(max(0, session["deadline"] - time.time())),
    }


async def complete(session_id: str, token: str | None = None) -> dict[str, Any]:
    async with _LOCK:
        session = _SESSIONS.get(session_id)
    if session is None:
        return {"ok": False, "status": 404, "error": "unknown pairing session"}
    if session["state"] in {"expired", "cancelled", "failed"}:
        return {
            "ok": False,
            "status": 410,
            "error": session["error"] or "the pairing session is no longer usable",
        }
    if session["state"] == "completed":
        return {"ok": True, "remote": session["name"], "session": session_id}
    if token is None:
        deadline = time.time() + 10
        while time.time() < deadline and not session["token"]:
            if session["state"] in {"expired", "cancelled", "failed"}:
                return {
                    "ok": False,
                    "status": 410,
                    "error": session["error"] or "the pairing session is no longer usable",
                }
            await asyncio.sleep(0.25)
        if not session["token"]:
            return {
                "ok": False,
                "status": 400,
                "error": "no token was captured yet; finish the browser login or paste a token",
            }
        payload = session["token"]
    else:
        payload = _token_from(token) or _valid_token(token)
        if payload is None:
            return {"ok": False, "status": 400, "error": "that does not look like an rclone token"}
    handle, temp_path = tempfile.mkstemp(prefix="kyara-pair-", suffix=".json")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(payload)
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            str(settings.cloud_skill),
            "pair",
            "complete",
            session["name"],
            "--token-file",
            temp_path,
            "--type",
            session["type"],
            "--json",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        out, err = await proc.communicate()
        text = out.decode("utf-8", "replace").strip()
        try:
            result = json.loads(text) if text else {}
        except json.JSONDecodeError:
            result = {}
        if proc.returncode != 0 or not result.get("ok"):
            message = str(
                result.get("error")
                or result.get("message")
                or err.decode("utf-8", "replace").strip()
                or "pairing failed"
            )
            session["state"] = "failed"
            session["error"] = message
            await _kill(session)
            return {"ok": False, "status": 400, "error": message}
    finally:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
    session["state"] = "completed"
    session["token"] = None
    await _kill(session)
    return {"ok": True, "remote": session["name"], "session": session_id}


async def status(session_id: str) -> dict[str, Any]:
    async with _LOCK:
        session = _SESSIONS.get(session_id)
    if session is None:
        return {"ok": False, "status": 404, "error": "unknown pairing session"}
    return {
        "ok": True,
        "state": session["state"],
        "link": session["link"],
        "remote": session["name"] if session["state"] == "completed" else "",
        "elapsed": int(max(0, time.time() - session["started"])),
        "error": session["error"],
    }


async def cancel(session_id: str) -> dict[str, Any]:
    async with _LOCK:
        session = _SESSIONS.get(session_id)
    if session is None:
        return {"ok": False, "status": 404, "error": "unknown pairing session"}
    if session["state"] not in TERMINAL:
        session["state"] = "cancelled"
        session["error"] = "cancelled by the user"
    reaper = session.get("reaper")
    if reaper is not None and not reaper.done():
        reaper.cancel()
    await _kill(session)
    return {"ok": True, "session": session_id, "state": session["state"]}


def sweep_orphans() -> int:
    if os.name != "nt":
        return 0
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='rclone.exe'\" | "
        "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
    )
    try:
        listing = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            timeout=30,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 0
    raw = listing.stdout.decode("utf-8", "replace").strip()
    if not raw:
        return 0
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return 0
    rows = data if isinstance(data, list) else [data]
    killed = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        command = str(row.get("CommandLine") or "").lower()
        pid = row.get("ProcessId")
        if "authorize" not in command or not pid:
            continue
        if int(pid) in PROTECTED_PIDS:
            continue
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(pid)],
                capture_output=True,
                timeout=20,
                creationflags=CREATE_NO_WINDOW,
            )
            killed += 1
        except (OSError, subprocess.TimeoutExpired):
            continue
    return killed


async def shutdown() -> None:
    async with _LOCK:
        sessions = list(_SESSIONS.values())
    for session in sessions:
        if session["state"] not in TERMINAL:
            session["state"] = "cancelled"
        for key in ("task", "reaper"):
            task = session.get(key)
            if task is not None and not task.done():
                task.cancel()
        await _kill(session)
