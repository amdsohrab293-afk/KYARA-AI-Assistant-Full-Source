from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .util import clip, fail

WINGET_GLOB = (
    "C:/Users/HP/AppData/Local/Microsoft/WinGet/Packages/"
    "Rclone.Rclone_*/rclone-*/rclone.exe"
)
CREATE_NO_WINDOW = 0x08000000

_BINARY: str | None = None
_RESOLVED = False


def resolve_binary() -> str | None:
    global _BINARY, _RESOLVED
    if _RESOLVED:
        return _BINARY
    _RESOLVED = True
    for candidate in sorted(glob.glob(WINGET_GLOB), reverse=True):
        if Path(candidate).is_file():
            _BINARY = candidate
            return _BINARY
    found = shutil.which("rclone")
    if found:
        _BINARY = found
        return _BINARY
    env = os.environ.get("KYARA_RCLONE_BIN", "").strip()
    if env and Path(env).is_file():
        _BINARY = str(Path(env))
        return _BINARY
    _BINARY = None
    return None


def config_path() -> Path:
    env = os.environ.get("KYARA_RCLONE_CONFIG", "").strip()
    if env:
        return Path(env).expanduser()
    appdata = os.environ.get("APPDATA", "").strip()
    base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return base / "rclone" / "rclone.conf"


def run(args: list[str], timeout: int = 120) -> tuple[int, str, str]:
    binary = resolve_binary()
    if binary is None:
        return 127, "", "rclone binary not found; install rclone or set KYARA_RCLONE_BIN"
    command = [binary, "--config", str(config_path())] + list(args)
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except subprocess.TimeoutExpired:
        return 124, "", f"rclone timed out after {timeout}s"
    except OSError as exc:
        return 126, "", f"rclone could not start: {exc}"
    out = proc.stdout.decode("utf-8", "replace").strip()
    err = proc.stderr.decode("utf-8", "replace").strip()
    return proc.returncode, out, err


def run_json(args: list[str], timeout: int = 120) -> tuple[int, Any, str]:
    code, out, err = run(args, timeout=timeout)
    if code != 0:
        return code, None, err
    if not out:
        return code, None, ""
    try:
        return code, json.loads(out), ""
    except json.JSONDecodeError as exc:
        return code, None, f"rclone returned unparsable json: {exc}"


def map_error(stderr: str, code: int = 0) -> str:
    text = (stderr or "").lower()
    if "directory not found" in text or "object not found" in text:
        return "path does not exist on the remote"
    if "didn't find section in config file" in text or "did not find section in config file" in text:
        return "remote is not configured"
    if "401" in text or "invalid_grant" in text or "token expired" in text or "invalid credentials" in text:
        return "the Google token is expired or revoked; re-pair the account"
    if "403" in text or "insufficientpermissions" in text or "storagequotaexceeded" in text:
        return "the account refused the operation (permission or quota)"
    if "429" in text or "ratelimitexceeded" in text:
        return "Google rate-limited the request; retry later"
    if "directory not empty" in text:
        return "the folder is not empty; use --force to purge"
    lines = [line.strip() for line in (stderr or "").splitlines() if line.strip()]
    if lines:
        return clip(lines[-1], 500)
    return f"rclone exited with code {code}"


def version() -> str:
    code, out, _err = run(["version"], timeout=30)
    if code != 0 or not out:
        return ""
    for line in out.splitlines():
        if line.strip().startswith("rclone v"):
            return line.strip()
    return out.splitlines()[0].strip()


def require_binary() -> dict[str, Any] | None:
    if resolve_binary() is None:
        return fail("rclone binary not found; install rclone or set KYARA_RCLONE_BIN")
    return None
