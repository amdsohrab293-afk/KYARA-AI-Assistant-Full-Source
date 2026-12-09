from __future__ import annotations

import html
from typing import Any

from .util import fail, ok, require_windows, run_ps

TOAST_TEMPLATE = (
    '<toast><visual><binding template="ToastText02">'
    '<text id="1">{title}</text><text id="2">{body}</text>'
    "</binding></visual></toast>"
)


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def notify(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    if not args:
        return fail("usage: notify MSG [--title T] [--subtitle S]")
    title = "Kyara"
    subtitle = ""
    message_parts: list[str] = []
    index = 0
    while index < len(args):
        token = args[index]
        if token == "--title" and index + 1 < len(args):
            title = args[index + 1]
            index += 2
            continue
        if token == "--subtitle" and index + 1 < len(args):
            subtitle = args[index + 1]
            index += 2
            continue
        message_parts.append(token)
        index += 1
    message = " ".join(message_parts).strip()
    if not message:
        return fail("notify needs a message")
    body = f"{message} - {subtitle}" if subtitle else message
    if ctx.get("dry_run"):
        return ok(f"dry-run: would notify {title!r}: {body!r}", title=title, body=body, dry_run=True)
    xml = TOAST_TEMPLATE.format(title=html.escape(title), body=html.escape(body))
    script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
        "ContentType=WindowsRuntime]|Out-Null;"
        "$xml=New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$xml.LoadXml({_ps_quote(xml)});"
        "$toast=New-Object Windows.UI.Notifications.ToastNotification $xml;"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Kyara')"
        ".Show($toast);'dispatched'"
    )
    code, out, err = run_ps(script, timeout=30)
    if code != 0 or "dispatched" not in out:
        return fail(f"notification failed: {err or out}")
    return ok(f"notification dispatched: {title} / {body}", title=title, body=body)


def _voices() -> list[str]:
    import win32com.client

    speaker = win32com.client.Dispatch("SAPI.SpVoice")
    return [speaker.GetVoices().Item(index).GetDescription() for index in range(speaker.GetVoices().Count)]


def say(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    if not args:
        return fail("usage: say TEXT [--voice V] [--rate N]")
    voice = None
    rate = 0
    parts: list[str] = []
    index = 0
    while index < len(args):
        token = args[index]
        if token == "--voice" and index + 1 < len(args):
            voice = args[index + 1]
            index += 2
            continue
        if token == "--rate" and index + 1 < len(args):
            try:
                rate = int(args[index + 1])
            except ValueError:
                return fail(f"say --rate needs an integer, got {args[index + 1]!r}")
            index += 2
            continue
        parts.append(token)
        index += 1
    text = " ".join(parts).strip()
    if not text:
        return fail("say needs text")
    if ctx.get("dry_run"):
        return ok(f"dry-run: would say {text!r}", text=text, voice=voice, rate=rate, dry_run=True)
    try:
        import win32com.client

        speaker = win32com.client.Dispatch("SAPI.SpVoice")
        selected = None
        if voice:
            voices = speaker.GetVoices()
            for position in range(voices.Count):
                item = voices.Item(position)
                if voice.lower() in item.GetDescription().lower():
                    selected = item
                    break
            if selected is None:
                available = [voices.Item(position).GetDescription() for position in range(voices.Count)]
                return fail(f"voice {voice!r} not found; available: {', '.join(available)}")
            speaker.Voice = selected
        speaker.Rate = max(-10, min(10, rate))
        try:
            speaker.Speak(text)
            path = "sapi"
        except Exception:
            path = _speak_via_wav(speaker, text)
    except Exception as exc:
        return fail(f"say failed: {exc}")
    return ok(
        f"spoke {len(text)} characters via {path}",
        text=text,
        voice=voice or "default",
        rate=rate,
        path=path,
    )


def _speak_via_wav(speaker: Any, text: str) -> str:
    import os
    import tempfile
    import wave

    import numpy as np
    import sounddevice as sd
    import win32com.client

    from . import audio

    device = audio.probe_output()
    if not device:
        raise OSError("SAPI could not open the default audio device and no sounddevice output opened")
    path = os.path.join(tempfile.gettempdir(), "kyara-tts.wav")
    stream = win32com.client.Dispatch("SAPI.SpFileStream")
    stream.Open(path, 3, False)
    speaker.AudioOutputStream = stream
    try:
        speaker.Speak(text)
    finally:
        stream.Close()
    with wave.open(path, "rb") as handle:
        rate = handle.getframerate()
        frames = handle.getnframes()
        samples = np.frombuffer(handle.readframes(frames), dtype="<i2").astype("float32") / 32768.0
    target = int(device["samplerate"])
    if rate != target and samples.size:
        from scipy.signal import resample_poly

        divisor = 0
        for candidate in (1, 2, 3, 4, 5, 6, 8):
            if rate * candidate == target:
                divisor = candidate
                break
        if divisor:
            samples = resample_poly(samples, divisor, 1)
        else:
            positions = np.linspace(0.0, 1.0, samples.size, endpoint=False)
            samples = np.interp(
                np.linspace(0.0, 1.0, int(samples.size * target / rate), endpoint=False),
                positions,
                samples,
            ).astype("float32")
    sd.play(samples, samplerate=target, device=device["index"])
    sd.wait()
    return f"wav via {device['hostapi']} device {device['index']}"
