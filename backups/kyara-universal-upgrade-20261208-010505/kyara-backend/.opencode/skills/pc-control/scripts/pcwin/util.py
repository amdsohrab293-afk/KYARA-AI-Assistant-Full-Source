from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

POWERSHELL = "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
PS_PRELUDE = (
    "[Console]::OutputEncoding=[Text.UTF8Encoding]::new();"
    "$OutputEncoding=[Text.UTF8Encoding]::new();"
)


def ok(message: str = "", **fields: Any) -> dict[str, Any]:
    result: dict[str, Any] = {"ok": True, "message": message}
    result.update(fields)
    return result


def fail(message: str, **fields: Any) -> dict[str, Any]:
    result: dict[str, Any] = {"ok": False, "message": message, "error": message}
    result.update(fields)
    return result


def emit(result: dict[str, Any], as_json: bool = False) -> int:
    if as_json:
        print(json.dumps(result, indent=2, default=str))
    else:
        print(result.get("message") or ("ok" if result.get("ok") else "failed"))
    return 0 if result.get("ok") else 1


def run_ps(script: str, timeout: int = 60) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", PS_PRELUDE + script],
            capture_output=True,
            timeout=timeout,
        )
    except FileNotFoundError:
        return 127, "", f"powershell not found at {POWERSHELL}"
    except subprocess.TimeoutExpired:
        return 124, "", f"powershell timed out after {timeout}s"
    out = proc.stdout.decode("utf-8", "replace").strip()
    err = proc.stderr.decode("utf-8", "replace").strip()
    return proc.returncode, out, err


def require_windows() -> dict[str, Any] | None:
    if sys.platform != "win32":
        return fail(f"this skill is Windows-only, running on {sys.platform}")
    return None


def require_force(force: bool, action: str) -> dict[str, Any] | None:
    if not force:
        return fail(f"{action} is destructive and needs an explicit --force flag")
    return None
