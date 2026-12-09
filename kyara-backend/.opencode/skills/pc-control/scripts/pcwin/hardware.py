from __future__ import annotations

import math
from typing import Any

from . import audio
from .util import fail, ok, require_windows

TONE_SECONDS = 0.45
GAP_SECONDS = 0.15
TONES = (440.0, 660.0, 880.0, 1320.0)
SWEEP_START = 300.0
SWEEP_END = 3000.0
SWEEP_SECONDS = 1.2


def _record(seconds: float) -> tuple[Any, dict[str, Any]]:
    import sounddevice as sd

    device = audio.probe_input()
    if not device:
        raise OSError("no working input device found on any host API")
    frames = int(device["samplerate"] * seconds)
    recording = sd.rec(
        frames,
        samplerate=device["samplerate"],
        channels=1,
        dtype="float32",
        device=device["index"],
    )
    sd.wait()
    return recording, device


def _stats(recording: Any) -> dict[str, float]:
    import numpy as np

    samples = np.asarray(recording, dtype="float32").reshape(-1)
    if samples.size == 0:
        return {"peak": 0.0, "rms": 0.0, "clipping": 0.0, "floor": 0.0, "snr": 0.0}
    absolute = np.abs(samples)
    peak = float(absolute.max())
    rms = float(np.sqrt(np.mean(np.square(samples))))
    clipping = float(np.mean(absolute >= 0.999) * 100.0)
    frame = max(1, int(0.02 * 44100))
    usable = samples[: samples.size - (samples.size % frame)]
    if usable.size:
        chunks = usable.reshape(-1, frame)
        energies = np.sqrt(np.mean(np.square(chunks), axis=1))
        floor = float(np.percentile(energies, 10))
    else:
        floor = 0.0
    snr = 20.0 * math.log10(rms / floor) if floor > 0 and rms > 0 else 0.0
    return {
        "peak": round(peak, 4),
        "rms": round(rms, 4),
        "clipping": round(clipping, 3),
        "floor": round(floor, 5),
        "snr": round(snr, 2),
    }


def mic_test(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    seconds = 3.0
    if "--seconds" in args:
        position = args.index("--seconds")
        if position + 1 >= len(args):
            return fail("mic-test --seconds needs a number")
        try:
            seconds = float(args[position + 1])
        except ValueError:
            return fail(f"mic-test --seconds needs a number, got {args[position + 1]!r}")
    if seconds <= 0 or seconds > 30:
        return fail("mic-test --seconds must be between 0 and 30")
    if ctx.get("dry_run"):
        return ok(f"dry-run: would record {seconds}s from the microphone", seconds=seconds, dry_run=True)
    try:
        recording, device = _record(seconds)
    except Exception as exc:
        return fail(
            f"microphone capture failed: {exc} "
            "(check Settings > Privacy > Microphone and that a mic is connected)"
        )
    stats = _stats(recording)
    if stats["peak"] < 0.001:
        verdict = "silent: no signal at all, likely muted, denied by privacy settings, or a dead device"
    elif stats["peak"] < 0.01:
        verdict = "very quiet: signal present but near the noise floor, check the input level"
    elif stats["clipping"] > 5.0:
        verdict = "clipping: input level too hot, lower the microphone gain"
    elif stats["snr"] < 6.0:
        verdict = "noisy: signal present but the noise floor is high"
    else:
        verdict = "healthy: clear signal above the noise floor"
    return ok(
        f"mic peak {stats['peak']} snr {stats['snr']}dB via {device['hostapi']} "
        f"device {device['index']} @ {device['samplerate']}Hz - {verdict}",
        seconds=seconds,
        hostapi=device["hostapi"],
        device_index=device["index"],
        device_name=device["name"],
        samplerate=device["samplerate"],
        verdict=verdict,
        **stats,
    )


def _tone(frequency: float, samplerate: int, seconds: float, amplitude: float = 0.35) -> Any:
    import numpy as np

    count = int(samplerate * seconds)
    timeline = np.arange(count, dtype="float32") / samplerate
    wave = amplitude * np.sin(2.0 * math.pi * frequency * timeline)
    fade = max(1, int(samplerate * 0.02))
    envelope = np.ones(count, dtype="float32")
    envelope[:fade] = np.linspace(0.0, 1.0, fade, dtype="float32")
    envelope[-fade:] = np.linspace(1.0, 0.0, fade, dtype="float32")
    return (wave * envelope).astype("float32")


def _sweep(samplerate: int) -> Any:
    import numpy as np

    count = int(samplerate * SWEEP_SECONDS)
    timeline = np.arange(count, dtype="float32") / samplerate
    duration = SWEEP_SECONDS
    phase = 2.0 * math.pi * (SWEEP_START * timeline + (SWEEP_END - SWEEP_START) * timeline**2 / (2.0 * duration))
    wave = 0.3 * np.sin(phase)
    fade = max(1, int(samplerate * 0.02))
    envelope = np.ones(count, dtype="float32")
    envelope[:fade] = np.linspace(0.0, 1.0, fade, dtype="float32")
    envelope[-fade:] = np.linspace(1.0, 0.0, fade, dtype="float32")
    return (wave * envelope).astype("float32")


def _play(samples: Any, samplerate: int, index: int) -> None:
    import sounddevice as sd

    sd.play(samples, samplerate=samplerate, device=index)
    sd.wait()


def speaker_test(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    measure = "--measure" in args
    duration = TONE_SECONDS
    if "--duration" in args:
        position = args.index("--duration")
        if position + 1 >= len(args):
            return fail("speaker-test --duration needs a number")
        try:
            duration = float(args[position + 1])
        except ValueError:
            return fail(f"speaker-test --duration needs a number, got {args[position + 1]!r}")
    if duration <= 0 or duration > 10:
        return fail("speaker-test --duration must be between 0 and 10")
    if ctx.get("dry_run"):
        return ok(
            f"dry-run: would play {len(TONES)} tones plus a sweep for {duration}s each",
            tones=list(TONES),
            duration=duration,
            dry_run=True,
        )
    device = audio.probe_output()
    if not device:
        return fail("no working output device found on any host API")
    samplerate = device["samplerate"]
    try:
        for frequency in TONES:
            _play(_tone(frequency, samplerate, duration), samplerate, device["index"])
        _play(_sweep(samplerate), samplerate, device["index"])
    except Exception as exc:
        return fail(f"speaker playback failed: {exc}")
    base = {
        "hostapi": device["hostapi"],
        "device_index": device["index"],
        "device_name": device["name"],
        "samplerate": samplerate,
        "tones": list(TONES),
        "duration": duration,
    }
    if not measure:
        return ok(
            f"played {len(TONES)} tones and a sweep through {device['hostapi']} device "
            f"{device['index']} - playback completed, but that is not proof sound was heard; "
            "rerun with --measure to record through the mic",
            measured=False,
            **base,
        )
    try:
        recording, input_device = _record(len(TONES) * (duration + GAP_SECONDS) + SWEEP_SECONDS + 0.5)
    except Exception as exc:
        return fail(f"speaker-test --measure could not record through the mic: {exc}", measured=False, **base)
    heard = _detect_tones(recording, input_device["samplerate"])
    return ok(
        f"measured {len(heard['heard'])}/{len(TONES)} tones heard via {input_device['hostapi']} "
        f"mic {input_device['index']}: {heard['summary']}",
        measured=True,
        heard=heard["heard"],
        missing=heard["missing"],
        summary=heard["summary"],
        mic_hostapi=input_device["hostapi"],
        mic_device_index=input_device["index"],
        **base,
    )


def _detect_tones(recording: Any, samplerate: int) -> dict[str, Any]:
    import numpy as np

    samples = np.asarray(recording, dtype="float32").reshape(-1)
    heard: list[float] = []
    missing: list[float] = []
    for frequency in TONES:
        window = int(samplerate * 0.1)
        if samples.size < window:
            missing.append(frequency)
            continue
        best = 0.0
        step = max(1, window // 2)
        for start in range(0, samples.size - window, step):
            chunk = samples[start : start + window]
            spectrum = np.abs(np.fft.rfft(chunk * np.hanning(window)))
            bins = np.fft.rfftfreq(window, 1.0 / samplerate)
            band = (bins > frequency * 0.97) & (bins < frequency * 1.03)
            if not band.any():
                continue
            energy = float(spectrum[band].max())
            total = float(spectrum.mean()) + 1e-9
            best = max(best, energy / total)
        if best > 8.0:
            heard.append(frequency)
        else:
            missing.append(frequency)
    summary = "heard " + (", ".join(f"{value:g}Hz" for value in heard) or "nothing")
    if missing:
        summary += "; not heard " + ", ".join(f"{value:g}Hz" for value in missing)
    return {"heard": heard, "missing": missing, "summary": summary}
