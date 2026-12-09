from __future__ import annotations

import json
import socket
import urllib.request
from typing import Any

from . import audio
from .util import fail, ok, require_windows, run_ps

BATTERY_STATUS = {
    1: "discharging",
    2: "ac",
    3: "fully charged",
    4: "low",
    5: "critical",
    6: "charging",
    7: "charging high",
    8: "charging low",
    9: "charging critical",
}


def battery(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    script = (
        "Get-CimInstance -ClassName Win32_Battery | "
        "Select-Object -First 1 EstimatedChargeRemaining,BatteryStatus | "
        "ConvertTo-Json -Compress"
    )
    code, out, err = run_ps(script)
    if code != 0:
        return fail(f"battery query failed: {err or out}")
    if not out:
        return ok("no battery (desktop)", percent=None, status="no battery (desktop)")
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return fail(f"battery query returned unparsable output: {out[:200]}")
    percent = data.get("EstimatedChargeRemaining")
    status_code = data.get("BatteryStatus")
    status = BATTERY_STATUS.get(status_code, f"unknown ({status_code})")
    return ok(
        f"battery {percent}% ({status})",
        percent=percent,
        status=status,
        status_code=status_code,
    )


def volume(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    if not args:
        return fail("usage: volume get|set N|up [N]|down [N]|mute|unmute")
    action = args[0].lower()
    rest = args[1:]
    try:
        if action == "get":
            level = audio.get_volume()
            muted = audio.get_mute()
            return ok(
                f"volume {level}%{' (muted)' if muted else ''}",
                volume=level,
                muted=muted,
            )
        if action == "set":
            if not rest:
                return fail("usage: volume set N")
            try:
                target = float(rest[0])
            except ValueError:
                return fail(f"volume set needs a number, got {rest[0]!r}")
            level = audio.set_volume(target)
            return ok(f"volume set to {level}%", volume=level, muted=audio.get_mute())
        if action in {"up", "down"}:
            step = 10.0
            if rest:
                try:
                    step = float(rest[0])
                except ValueError:
                    return fail(f"volume {action} needs a numeric step, got {rest[0]!r}")
            current = audio.get_volume()
            target = current + step if action == "up" else current - step
            level = audio.set_volume(target)
            return ok(
                f"volume {action} {step:g}%: {current}% -> {level}%",
                volume=level,
                previous=current,
                muted=audio.get_mute(),
            )
        if action == "mute":
            audio.set_mute(True)
            return ok("volume muted", volume=audio.get_volume(), muted=True)
        if action == "unmute":
            audio.set_mute(False)
            return ok("volume unmuted", volume=audio.get_volume(), muted=False)
    except OSError as exc:
        return fail(f"volume {action} failed: {exc}")
    return fail(f"unknown volume action {action!r}")


def brightness(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    action = args[0].lower() if args else "get"
    if action == "get":
        script = (
            "Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightness "
            "-ErrorAction Stop | Select-Object -First 1 -ExpandProperty CurrentBrightness"
        )
        code, out, err = run_ps(script)
        if code != 0 or not out.strip().isdigit():
            return fail(
                "brightness unsupported on this display "
                "(WmiMonitorBrightness is not exposed; desktop monitors usually are not)",
                supported=False,
            )
        return ok(f"brightness {out.strip()}%", brightness=int(out.strip()), supported=True)
    if action == "set":
        if not args[1:]:
            return fail("usage: brightness set N")
        try:
            level = int(args[1])
        except ValueError:
            return fail(f"brightness set needs an integer, got {args[1]!r}")
        if not 0 <= level <= 100:
            return fail("brightness set needs a value between 0 and 100")
        script = (
            "(Get-CimInstance -Namespace root/wmi "
            "-ClassName WmiMonitorBrightnessMethods -ErrorAction Stop) | "
            f"ForEach-Object {{ $_.WmiSetBrightness(1, {level}) }}"
        )
        code, out, err = run_ps(script)
        if code != 0:
            return fail(
                "brightness unsupported on this display "
                "(WmiMonitorBrightnessMethods is not exposed; desktop monitors usually are not)",
                supported=False,
            )
        return ok(f"brightness set to {level}%", brightness=level, supported=True)
    return fail(f"unknown brightness action {action!r}")


def _local_ip() -> str:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()


def ip(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    local = _local_ip()
    if "--public" not in args:
        return ok(f"local ip {local}", local=local, public=None)
    try:
        request = urllib.request.Request(
            "https://api.ipify.org", headers={"User-Agent": "Mozilla/5.0"}
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            public = response.read().decode("utf-8", "replace").strip()
    except Exception as exc:
        return fail(f"public ip lookup failed: {exc}", local=local, public=None)
    return ok(f"local ip {local}, public ip {public}", local=local, public=public)


def apps(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    import psutil

    show_all = "--all" in args
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    snapshot = [
        (proc.info["pid"], proc.info.get("name") or "")
        for proc in psutil.process_iter(["pid", "name"])
    ]
    for pid, name in snapshot:
        if not name:
            continue
        if not show_all and not _has_window(pid):
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        entries.append({"name": name, "pid": pid})
    entries.sort(key=lambda item: item["name"].lower())
    label = "processes" if show_all else "windowed apps"
    listing = ", ".join(item["name"] for item in entries)
    return ok(f"{len(entries)} {label}: {listing}", count=len(entries), apps=entries)


def _has_window(pid: int) -> bool:
    import win32gui
    import win32process

    found = {"value": False}

    def callback(hwnd: int, _extra: Any) -> bool:
        if win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd):
            if win32process.GetWindowThreadProcessId(hwnd)[1] == pid:
                found["value"] = True
                return False
        return True

    try:
        win32gui.EnumWindows(callback, None)
    except Exception:
        return False
    return found["value"]


def doctor(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    from . import doctor as doctor_module

    return doctor_module.report(args, ctx)
