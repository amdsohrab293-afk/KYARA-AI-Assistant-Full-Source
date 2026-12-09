from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from pcwin import apps, audio, capture, hardware, input as input_module, output, system, web
from pcwin.util import fail, ok

NOT_COVERED = [
    "brightness set on a desktop monitor (WMI class not exposed)",
    "media status is approximate: Windows exposes no reliable now-playing query here",
    "browser and yt actions need a Chrome-family window in the foreground",
    "notification delivery is dispatched but not visually confirmed",
    "speaker-test without --measure cannot prove sound was heard",
    "web and youtube open a browser but do not verify the page rendered",
    "no shutdown, restart, logout, sleep or file deletion verbs exist by design",
]

CTX: dict[str, Any] = {"dry_run": False, "force": False, "json": False}
DRY: dict[str, Any] = {"dry_run": True, "force": False, "json": False}


def _clipboard_snapshot() -> str | None:
    try:
        import win32clipboard
        import win32con

        win32clipboard.OpenClipboard()
        try:
            if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                return win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
            return None
        finally:
            win32clipboard.CloseClipboard()
    except Exception:
        return None


def _clipboard_restore(text: str | None) -> None:
    try:
        import win32clipboard
        import win32con

        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            if text is not None:
                win32clipboard.SetClipboardText(text, win32con.CF_UNICODETEXT)
        finally:
            win32clipboard.CloseClipboard()
    except Exception:
        return


def main() -> int:
    results: list[tuple[int, str, bool, str]] = []
    counter = {"value": 0}

    def check(label: str, condition: bool, detail: str) -> None:
        counter["value"] += 1
        results.append((counter["value"], label, condition, detail))

    original_volume = None
    try:
        original_volume = audio.get_volume()
    except Exception:
        original_volume = None
    original_clipboard = _clipboard_snapshot()

    try:
        doctor = system.doctor([], CTX)
        check("doctor", bool(doctor.get("ok")), (doctor.get("message") or "").splitlines()[0] if doctor.get("message") else "no output")

        battery = system.battery([], CTX)
        check("battery", bool(battery.get("ok")), battery.get("message", ""))

        ip_result = system.ip([], CTX)
        check("ip", bool(ip_result.get("ok")), ip_result.get("message", ""))

        if original_volume is not None:
            set_result = system.volume(["set", "50"], CTX)
            read_back = system.volume(["get"], CTX)
            restored = system.volume(["set", str(original_volume)], CTX)
            after = system.volume(["get"], CTX)
            check(
                "volume round-trip",
                bool(set_result.get("ok") and read_back.get("ok") and restored.get("ok"))
                and abs(float(read_back.get("volume", -1)) - 50.0) < 1.5
                and abs(float(after.get("volume", -1)) - float(original_volume)) < 1.5,
                f"{original_volume}% -> 50% -> {read_back.get('volume')}% -> restored {after.get('volume')}%",
            )
        else:
            check("volume round-trip", False, "CoreAudio volume endpoint unavailable")

        brightness = system.brightness(["get"], CTX)
        check(
            "brightness get",
            bool(brightness.get("ok")) or brightness.get("supported") is False,
            brightness.get("message", ""),
        )

        set_clip = capture.clipboard(["set", "KYARA-GATE"], CTX)
        get_clip = capture.clipboard(["get"], CTX)
        check(
            "clipboard round-trip",
            bool(set_clip.get("ok") and get_clip.get("ok")) and get_clip.get("text") == "KYARA-GATE",
            f"read back {get_clip.get('text')!r}",
        )

        shot_path = Path(tempfile.gettempdir()) / "kyara-gate-shot.png"
        shot = capture.screenshot([str(shot_path)], CTX)
        check(
            "screenshot",
            bool(shot.get("ok")) and shot_path.is_file() and shot_path.stat().st_size > 1000,
            f"{shot.get('width')}x{shot.get('height')} {shot_path.stat().st_size if shot_path.is_file() else 0} bytes",
        )

        notify = output.notify(["gate check", "--title", "KYARA"], CTX)
        check("notify", bool(notify.get("ok")), notify.get("message", ""))

        say = output.say(["gate check"], CTX)
        check("say", bool(say.get("ok")), say.get("message", ""))

        opened = apps.dispatch(["open", "notepad"], CTX)
        is_running = apps.dispatch(["running", "notepad"], CTX)
        front = apps.dispatch(["front"], CTX)
        quit_result = apps.dispatch(["quit", "notepad"], CTX)
        check(
            "app open/running/front/quit",
            bool(opened.get("ok") and is_running.get("running") and front.get("ok") and quit_result.get("ok")),
            f"open={opened.get('ok')} running={is_running.get('running')} front={front.get('title')!r} quit={quit_result.get('ok')}",
        )

        web_dry = web.web(["google.com"], DRY)
        check("web dry-run", bool(web_dry.get("ok")) and web_dry.get("url") == "https://google.com", str(web_dry.get("url")))

        yt_dry = web.youtube(["search", "lofi beats"], DRY)
        check("youtube dry-run", bool(yt_dry.get("ok")), str(yt_dry.get("results_url")))

        keys_dry = input_module.keys(["ctrl+shift+t"], DRY)
        check("keys dry-run", bool(keys_dry.get("ok")), str(keys_dry.get("vk_codes")))

        type_dry = input_module.type_verb(["hello"], DRY)
        check("type dry-run", bool(type_dry.get("ok")), str(type_dry.get("text")))

        browser_dry = input_module.browser(["new-tab"], DRY)
        check("browser dry-run", bool(browser_dry.get("ok")), str(browser_dry.get("combo")))

        yt_action_dry = input_module.yt(["play-pause"], DRY)
        check("yt dry-run", bool(yt_action_dry.get("ok")), str(yt_action_dry.get("combo")))

        media = input_module.media(["status"], CTX)
        check("media status", bool(media.get("ok")), media.get("message", ""))

        mic = hardware.mic_test(["--seconds", "1"], CTX)
        check("mic-test", bool(mic.get("ok")), f"{mic.get('hostapi')} peak {mic.get('peak')} snr {mic.get('snr')}")

        speaker_dry = hardware.speaker_test([], DRY)
        check("speaker-test dry-run", bool(speaker_dry.get("ok")), str(speaker_dry.get("tones")))

        import ctypes

        size = ctypes.sizeof(input_module.INPUT)
        check("SendInput INPUT size", size == 40, f"{size} bytes")
    finally:
        if original_volume is not None:
            try:
                audio.set_volume(original_volume)
            except Exception:
                pass
        _clipboard_restore(original_clipboard)

    failures = [item for item in results if not item[2]]
    for number, label, passed, detail in results:
        print(f"[{number:02d}] {'PASS' if passed else 'FAIL'} {label}: {detail}")
    print("")
    print("NOT COVERED:")
    for item in NOT_COVERED:
        print(f"  - {item}")
    print("")
    print(f"{len(results) - len(failures)}/{len(results)} checks passed")
    if failures:
        print("failed: " + ", ".join(label for _number, label, passed, _detail in results if not passed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
