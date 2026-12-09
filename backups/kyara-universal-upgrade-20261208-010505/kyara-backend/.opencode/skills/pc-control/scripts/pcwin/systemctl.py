"""Safe system controls: volume, brightness, radios, session and power actions.

Every action returns {"ok", "message"} plus verification fields where the state
can be read back. Nothing here needs elevation; denied access is reported.
"""

from __future__ import annotations

import subprocess
from typing import Any

from . import audio, system
from .util import fail, ok, require_windows

WIFI_INTERFACE = "Wi-Fi"


def _run(command: list[str], timeout: float = 20.0) -> tuple[int, str]:
    try:
        proc = subprocess.run(command, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)
    text = (proc.stdout + proc.stderr).decode("utf-8", "replace").strip()
    return proc.returncode, text


def _level(value: Any) -> int | None:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        return None
    return number if 0 <= number <= 100 else None


def volume_set(level: Any) -> dict[str, Any]:
    target = _level(level)
    if target is None:
        return fail(f"volume level must be 0-100, got {level!r}")
    try:
        audio.set_volume(float(target))
        actual = audio.get_volume()
    except Exception as exc:
        return fail(f"could not set volume: {exc}")
    return ok(f"volume set to {round(actual)}%", volume=round(actual), verified=abs(actual - target) <= 2)


def volume_read() -> dict[str, Any]:
    try:
        return ok(f"volume {round(audio.get_volume())}%", volume=round(audio.get_volume()), muted=audio.get_mute())
    except Exception as exc:
        return fail(f"could not read volume: {exc}")


def mute() -> dict[str, Any]:
    try:
        audio.set_mute(True)
        return ok("muted", muted=audio.get_mute(), verified=audio.get_mute())
    except Exception as exc:
        return fail(f"could not mute: {exc}")


def unmute() -> dict[str, Any]:
    try:
        audio.set_mute(False)
        return ok("unmuted", muted=audio.get_mute(), verified=not audio.get_mute())
    except Exception as exc:
        return fail(f"could not unmute: {exc}")


def brightness_set(level: Any) -> dict[str, Any]:
    target = _level(level)
    if target is None:
        return fail(f"brightness level must be 0-100, got {level!r}")
    result = system.brightness(["set", str(target)], {})
    if not result.get("ok"):
        return result
    read = system.brightness([], {})
    actual = read.get("brightness")
    return ok(
        f"brightness set to {target}%",
        brightness=actual if actual is not None else target,
        verified=actual is not None and abs(int(actual) - target) <= 2,
    )


def brightness_read() -> dict[str, Any]:
    return system.brightness([], {})


def wifi(state: str) -> dict[str, Any]:
    wanted = (state or "").strip().lower()
    if wanted not in ("on", "off"):
        return fail(f"wifi needs state on or off, got {state!r}")
    code, text = _run(["netsh", "interface", "set", "interface", WIFI_INTERFACE, "enable" if wanted == "on" else "disable"])
    if code != 0:
        return fail(f"could not turn wifi {wanted}: {text[-200:] or 'access denied'}", state=wanted)
    _code, status = _run(["netsh", "wlan", "show", "interfaces"])
    radio = "on" if "State" in status and "connected" in status.lower() else "unknown"
    return ok(
        f"wifi {wanted} requested",
        state=wanted,
        verified=radio == wanted if radio != "unknown" else False,
        radio=radio,
    )


def bluetooth(state: str) -> dict[str, Any]:
    wanted = (state or "").strip().lower()
    if wanted not in ("on", "off"):
        return fail(f"bluetooth needs state on or off, got {state!r}")
    return fail(
        "bluetooth radio control is not supported on this Windows build",
        state=wanted,
        verified=False,
    )


def taskmgr() -> dict[str, Any]:
    try:
        subprocess.Popen(["cmd", "/c", "start", "", "taskmgr"], close_fds=True, shell=False)
    except OSError as exc:
        return fail(f"could not open Task Manager: {exc}")
    return ok("opened Task Manager")


def lock() -> dict[str, Any]:
    code, text = _run(["rundll32.exe", "user32.dll,LockWorkStation"])
    if code != 0:
        return fail(f"could not lock the workstation: {text[-200:]}")
    return ok("workstation locked")


def sleep() -> dict[str, Any]:
    code, text = _run(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
    if code != 0:
        return fail(f"could not suspend: {text[-200:]}")
    return ok("suspend requested")


def restart() -> dict[str, Any]:
    code, text = _run(["shutdown", "/r", "/t", "60"])
    if code != 0:
        return fail(f"could not schedule restart: {text[-200:]}")
    return ok("restart scheduled in 60s", delay=60)


def shutdown() -> dict[str, Any]:
    code, text = _run(["shutdown", "/s", "/t", "60"])
    if code != 0:
        return fail(f"could not schedule shutdown: {text[-200:]}")
    return ok("shutdown scheduled in 60s", delay=60)


def shutdown_cancel() -> dict[str, Any]:
    code, text = _run(["shutdown", "/a"])
    if code != 0:
        return fail(f"nothing to cancel: {text[-200:]}")
    return ok("pending shutdown cancelled")


def battery() -> dict[str, Any]:
    return system.battery([], {})


def status() -> dict[str, Any]:
    return ok(
        "system status",
        volume=volume_read().get("volume"),
        brightness=brightness_read().get("brightness"),
        battery=battery().get("percent"),
    )


_ACTIONS = {
    "volume_set": lambda level, state: volume_set(level),
    "volume": lambda level, state: volume_read(),
    "mute": lambda level, state: mute(),
    "unmute": lambda level, state: unmute(),
    "brightness_set": lambda level, state: brightness_set(level),
    "brightness": lambda level, state: brightness_read(),
    "wifi": lambda level, state: wifi(state),
    "bluetooth": lambda level, state: bluetooth(state),
    "taskmgr": lambda level, state: taskmgr(),
    "lock": lambda level, state: lock(),
    "sleep": lambda level, state: sleep(),
    "restart": lambda level, state: restart(),
    "shutdown": lambda level, state: shutdown(),
    "shutdown_cancel": lambda level, state: shutdown_cancel(),
    "battery": lambda level, state: battery(),
    "status": lambda level, state: status(),
}


def run_action(action: str, level: Any = None, state: str | None = None) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    handler = _ACTIONS.get((action or "").strip().lower())
    if handler is None:
        return fail(f"unknown system action {action!r}; known: {', '.join(sorted(_ACTIONS))}")
    return handler(level, state)


def dispatch(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail(f"usage: system ACTION ({', '.join(sorted(_ACTIONS))})")
    action = args[0].lower()
    level = args[1] if len(args) > 1 else None
    state = args[1] if len(args) > 1 else None
    return run_action(action, level, state)
