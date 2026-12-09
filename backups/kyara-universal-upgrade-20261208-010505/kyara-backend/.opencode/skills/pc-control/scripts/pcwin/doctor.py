from __future__ import annotations

import ctypes
import platform
import sys
import winreg
from typing import Any

from . import audio
from .util import fail, ok, require_windows, run_ps

MIC_PRIVACY_KEY = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"


def _screen() -> tuple[int, int]:
    user32 = ctypes.WinDLL("user32")
    return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))


def _mic_privacy() -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, MIC_PRIVACY_KEY) as key:
            value, _ = winreg.QueryValueEx(key, "Value")
            return str(value)
    except OSError:
        return "not set"


def _voices() -> list[str]:
    try:
        import win32com.client

        speaker = win32com.client.Dispatch("SAPI.SpVoice")
        voices = speaker.GetVoices()
        return [voices.Item(index).GetDescription() for index in range(voices.Count)]
    except Exception:
        return []


def _check(label: str, probe: Any, fix: str) -> dict[str, Any]:
    try:
        detail = probe()
    except Exception as exc:
        return {"family": label, "status": "blocked", "detail": str(exc), "fix": fix}
    return {"family": label, "status": "live", "detail": detail, "fix": ""}


def report(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    checks: list[dict[str, Any]] = []

    def volume_probe() -> str:
        return f"master {audio.get_volume()}% muted={audio.get_mute()}"

    checks.append(_check("volume", volume_probe, "CoreAudio endpoint unavailable; check the default playback device"))

    def brightness_battery_notify_probe() -> str:
        # One PowerShell spawn for three probes (PS cold start costs 2-4s each;
        # combining them keeps the doctor under the 30s plan-step cap).
        code, out, err = run_ps(
            "$b = try { Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightness "
            "-ErrorAction Stop | Select-Object -First 1 -ExpandProperty CurrentBrightness } "
            "catch { '' }; "
            "$bat = try { (Get-CimInstance -ClassName Win32_Battery -ErrorAction Stop | "
            "Select-Object -First 1).EstimatedChargeRemaining } catch { '' }; "
            "\"bright=$b battery=$bat toast-api-ok\""
        )
        if code != 0 or "toast-api-ok" not in out:
            raise OSError(err or out or "powershell.exe missing or blocked by policy")
        parts = dict(p.split("=", 1) for p in out.split() if "=" in p)
        bright, battery = parts.get("bright", ""), parts.get("battery", "")
        notes = ["powershell toast API reachable"]
        if bright.strip().isdigit():
            notes.append(f"brightness {bright.strip()}%")
        else:
            notes.append("internal panel only; desktop monitors expose no WMI brightness class, use the monitor OSD")
        if battery.strip():
            notes.append(f"battery {battery.strip()}%")
        else:
            notes.append("no battery (desktop)")
        return "; ".join(notes)

    checks.append(_check("brightness", brightness_battery_notify_probe, "WMI brightness/battery classes unavailable; powershell may be blocked by policy"))

    def clipboard_probe() -> str:
        import win32clipboard

        win32clipboard.OpenClipboard()
        win32clipboard.CloseClipboard()
        return "clipboard accessible"

    checks.append(_check("clipboard", clipboard_probe, "another process is holding the clipboard open"))

    def screenshot_probe() -> str:
        from PIL import ImageGrab

        image = ImageGrab.grab()
        return f"{image.width}x{image.height}"

    checks.append(_check("screenshot", screenshot_probe, "screen capture blocked; check display access"))

    def apps_probe() -> str:
        import win32gui

        return f"foreground hwnd {win32gui.GetForegroundWindow()}"

    checks.append(_check("apps", apps_probe, "win32gui unavailable; reinstall pywin32"))

    def input_probe() -> str:
        import ctypes as _ctypes

        size = _ctypes.sizeof(__import__("pcwin.input", fromlist=["INPUT"]).INPUT)
        if size != 40:
            raise OSError(f"INPUT struct is {size} bytes, expected 40")
        return f"SendInput INPUT struct {size} bytes"

    checks.append(_check("input", input_probe, "INPUT struct size mismatch breaks SendInput on x64"))

    def web_probe() -> str:
        import urllib.request

        request = urllib.request.Request("https://www.google.com", headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=5) as response:
            return f"https reachable ({response.status})"

    checks.append(_check("web", web_probe, "no outbound https; check proxy or firewall"))

    def youtube_probe() -> str:
        import urllib.request

        request = urllib.request.Request(
            "https://www.youtube.com/results?search_query=test", headers={"User-Agent": "Mozilla/5.0"}
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return f"youtube reachable ({response.status})"

    checks.append(_check("youtube", youtube_probe, "youtube unreachable; check network"))

    input_device = audio.probe_input()
    output_device = audio.probe_output()

    def mic_probe() -> str:
        if not input_device:
            raise OSError("no input device opened on WDM-KS, WASAPI, DirectSound or MME")
        return (
            f"{input_device['hostapi']} device {input_device['index']} "
            f"{input_device['name']} @ {input_device['samplerate']}Hz"
        )

    checks.append(
        _check(
            "mic",
            mic_probe,
            "Settings > Privacy & security > Microphone: enable microphone access and app access",
        )
    )

    def speaker_probe() -> str:
        if not output_device:
            raise OSError("no output device opened on WDM-KS, WASAPI, DirectSound or MME")
        return (
            f"{output_device['hostapi']} device {output_device['index']} "
            f"{output_device['name']} @ {output_device['samplerate']}Hz"
        )

    checks.append(_check("speaker", speaker_probe, "no playback device opened; check the default output device"))

    voices = _voices()

    def tts_probe() -> str:
        if not voices:
            raise OSError("SAPI.SpVoice returned no voices")
        return f"{len(voices)} voices: {', '.join(voices)}"

    checks.append(_check("tts", tts_probe, "install a SAPI voice via Settings > Time & language > Speech"))

    width, height = _screen()
    live = [check["family"] for check in checks if check["status"] == "live"]
    blocked = [check["family"] for check in checks if check["status"] == "blocked"]
    lines = [
        f"platform: {platform.platform()} ({platform.machine()})",
        f"python: {sys.version.split()[0]} at {sys.executable}",
        f"screen: {width}x{height}",
        f"mic privacy (HKCU ConsentStore\\microphone): {_mic_privacy()}",
        f"audio input: {input_device['hostapi']} device {input_device['index']} @ {input_device['samplerate']}Hz"
        if input_device
        else "audio input: none",
        f"audio output: {output_device['hostapi']} device {output_device['index']} @ {output_device['samplerate']}Hz"
        if output_device
        else "audio output: none",
        f"tts voices: {', '.join(voices) or 'none'}",
        f"live: {', '.join(live) or 'none'}",
        f"blocked: {', '.join(blocked) or 'none'}",
    ]
    for check in checks:
        if check["status"] == "blocked":
            lines.append(f"fix {check['family']}: {check['fix']}")
    return ok(
        "\n".join(lines),
        platform=platform.platform(),
        python=sys.version.split()[0],
        screen={"width": width, "height": height},
        mic_privacy=_mic_privacy(),
        input_device=input_device,
        output_device=output_device,
        voices=voices,
        checks=checks,
        live=live,
        blocked=blocked,
    )
