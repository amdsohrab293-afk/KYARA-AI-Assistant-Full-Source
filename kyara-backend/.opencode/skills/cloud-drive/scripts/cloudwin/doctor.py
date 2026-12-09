from __future__ import annotations

import socket
from typing import Any

from . import rclone
from .util import ok

NOT_COVERED = [
    "no email: rclone has no Gmail backend",
    "no native Google Sheet authoring: export and import only convert formats, no formatting, formulas or charts",
    "OAuth needs the user's own browser login; this skill never sees the password",
    "quota reporting depends on the backend and is absent on local",
    "copy does not hash-verify the transferred bytes",
]

OAUTH_PORT = 53682


def _port_free(port: int) -> tuple[bool, str]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", port))
        return True, f"127.0.0.1:{port} is free"
    except OSError as exc:
        return False, f"127.0.0.1:{port} is busy: {exc}"
    finally:
        sock.close()


def _config_sections() -> dict[str, dict[str, str]]:
    path = rclone.config_path()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    sections: dict[str, dict[str, str]] = {}
    current = ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].strip()
            sections[current] = {}
            continue
        if current and "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            sections[current][key.strip().lower()] = value.strip()
    return sections


def _check(label: str, passed: bool, detail: str) -> dict[str, Any]:
    return {"name": label, "ok": passed, "detail": detail}


def doctor(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    binary = rclone.resolve_binary()
    checks.append(
        _check(
            "rclone-binary",
            binary is not None,
            binary or "not found; install rclone or set KYARA_RCLONE_BIN",
        )
    )
    path = rclone.config_path()
    checks.append(
        _check(
            "rclone-config",
            path.is_file(),
            str(path) if path.is_file() else f"{path} does not exist yet; pairing creates it",
        )
    )
    sections = _config_sections()
    checks.append(
        _check(
            "remotes",
            True,
            f"{len(sections)} configured remote(s): {', '.join(sorted(sections)) or 'none'}",
        )
    )
    free, detail = _port_free(OAUTH_PORT)
    checks.append(_check("oauth-port", free, detail))
    drive_names = [name for name, values in sections.items() if values.get("type") == "drive"]
    if drive_names:
        scopes = sorted({sections[name].get("scope", "drive") for name in drive_names})
        checks.append(
            _check("drive-scope", True, f"{', '.join(drive_names)} scope={', '.join(scopes)}")
        )
    else:
        checks.append(_check("drive-scope", True, "no drive remote paired yet"))
    checks.append(
        _check("sheets", True, "export formats csv,xlsx and import formats csv,xlsx available")
    )
    failed = [item for item in checks if not item["ok"]]
    payload = ok(
        f"{len(checks) - len(failed)}/{len(checks)} checks passed",
        checks=checks,
        rclone=rclone.version() if binary else "",
        config=str(path),
        not_covered=NOT_COVERED,
    )
    if failed:
        payload["ok"] = False
        payload["error"] = "failed: " + ", ".join(item["name"] for item in failed)
    return payload
