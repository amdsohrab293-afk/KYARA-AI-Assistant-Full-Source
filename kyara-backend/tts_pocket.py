from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any

from config import BASE_DIR, settings

VOICE_DIR = BASE_DIR / "voices"
DEFAULT_VOICE_NAME = "kyara-realvoice"

_model: Any = None
_states: dict[str, Any] = {}
_lock = asyncio.Lock()


def voice_path(name: str | None = None) -> Path:
    target = (name or settings.pocket_voice or DEFAULT_VOICE_NAME).strip()
    candidate = Path(target)
    if candidate.suffix.lower() == ".safetensors":
        return candidate if candidate.is_absolute() else (BASE_DIR / candidate)
    return VOICE_DIR / f"{target}.safetensors"


def sample_path() -> Path:
    if settings.pocket_sample:
        return Path(settings.pocket_sample).expanduser()
    name = (settings.pocket_voice or DEFAULT_VOICE_NAME).strip()
    preferred = VOICE_DIR / f"{name}-sample.wav"
    if preferred.is_file():
        return preferred
    return VOICE_DIR / "sample.wav"


def available() -> bool:
    try:
        import pocket_tts  # noqa: F401
    except Exception:
        return False
    return True


def voice_ready(name: str | None = None) -> bool:
    return voice_path(name).is_file()


def _load_model() -> Any:
    global _model
    if _model is not None:
        return _model
    from pocket_tts import TTSModel

    language = (settings.pocket_language or "").strip().lower()
    if language in {"hinglish", "hindi", "hinglish_english"}:
        language = "english"
    kwargs: dict[str, Any] = {}
    if language:
        kwargs["language"] = language
    _model = TTSModel.load_model(**kwargs)
    return _model


def _state_for(name: str | None) -> Any:
    key = str(voice_path(name))
    if key in _states:
        return _states[key]
    model = _load_model()
    path = voice_path(name)
    if path.is_file():
        state = model.get_state_for_audio_prompt(str(path))
    else:
        sample = sample_path()
        if not sample.is_file():
            raise RuntimeError(
                f"no voice state at {path} and no sample at {sample}. "
                f"Run: python tts_pocket.py --build-voice <sample.wav>"
            )
        state = model.get_state_for_audio_prompt(str(sample))
    _states[key] = state
    return state


def build_voice(sample: str | Path, name: str | None = None) -> dict[str, Any]:
    from pocket_tts import export_model_state

    source = Path(sample).expanduser()
    if not source.is_file():
        return {"ok": False, "detail": f"sample not found: {source}"}
    if source.suffix.lower() not in {".wav", ".flac", ".mp3", ".ogg", ".m4a"}:
        return {"ok": False, "detail": f"unsupported sample format: {source.suffix}"}
    try:
        model = _load_model()
        state = model.get_state_for_audio_prompt(str(source))
        dest = voice_path(name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        export_model_state(state, str(dest))
    except Exception as exc:
        return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
    _states[str(dest)] = state
    return {"ok": True, "detail": str(dest), "voice": dest.stem, "bytes": dest.stat().st_size}


def _write_wav(samples: Any, sample_rate: int, dest: Path) -> None:
    import numpy as np

    array = samples.detach().cpu().numpy() if hasattr(samples, "detach") else np.asarray(samples)
    array = np.asarray(array, dtype=np.float32).reshape(-1)
    peak = float(np.abs(array).max()) if array.size else 0.0
    if peak > 1.0:
        array = array / peak
    pcm = (np.clip(array, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(dest), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(int(sample_rate))
        handle.writeframes(pcm.tobytes())


def _output_devices() -> list[int]:
    import sounddevice as sd

    rows: list[tuple[int, int]] = []
    for index, device in enumerate(sd.query_devices()):
        if device["max_output_channels"] < 1:
            continue
        hostapi = sd.query_hostapis(device["hostapi"])["name"].lower()
        rank = 0 if "wdm-ks" in hostapi else 1 if "wasapi" in hostapi else 2
        rows.append((rank, index))
    rows.sort()
    return [index for _, index in rows]


def _play(samples: Any, sample_rate: int) -> str:
    import numpy as np
    import sounddevice as sd
    from scipy.signal import resample_poly

    array = samples.detach().cpu().numpy() if hasattr(samples, "detach") else np.asarray(samples)
    array = np.asarray(array, dtype=np.float32).reshape(-1)
    peak = float(np.abs(array).max()) if array.size else 0.0
    if peak > 1.0:
        array = array / peak
    last: Exception | None = None
    for device in _output_devices():
        for target in (sample_rate, 44100, 48000):
            try:
                if target == sample_rate:
                    block = array
                else:
                    from math import gcd

                    divisor = gcd(int(sample_rate), int(target))
                    block = resample_poly(array, int(target) // divisor, int(sample_rate) // divisor)
                sd.play(np.ascontiguousarray(block, dtype=np.float32), int(target), device=device)
                sd.wait()
                return f"sounddevice:{device}@{target}"
            except Exception as exc:
                last = exc
                continue
    raise RuntimeError(f"no output device could play the audio: {last}")


def _chunks(text: str, limit: int = 40) -> list[str]:
    import re

    parts = [p.strip() for p in re.split(r"(?<=[.!?;,])\s+", text) if p.strip()]
    chunks: list[str] = []
    current = ""
    for part in parts:
        candidate = f"{current} {part}".strip()
        if current and len(candidate.split()) > limit:
            chunks.append(current)
            current = part
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks or [text]


def _render(text: str, name: str | None) -> tuple[Any, int, str]:
    import numpy as np

    import hinglish

    model = _load_model()
    state = _state_for(name)
    spoken = hinglish.normalize(text)
    pieces = []
    for chunk in _chunks(spoken):
        audio = model.generate_audio(state, chunk)
        array = audio.detach().cpu().numpy().reshape(-1) if hasattr(audio, "detach") else np.asarray(audio).reshape(-1)
        pieces.append(np.asarray(array, dtype=np.float32))
    merged = np.concatenate(pieces) if len(pieces) > 1 else pieces[0]
    rate = int(getattr(model, "sample_rate", 24000) or 24000)
    return merged, rate, "pocket"


async def speak(text: str, voice: str | None = None, rate: int | None = None) -> dict[str, Any]:
    body = (text or "").strip()
    if not body:
        return {"ok": False, "route": "pocket", "detail": "text is required"}
    if not available():
        return {"ok": False, "route": "pocket", "detail": "pocket-tts is not installed"}
    async with _lock:
        try:
            audio, sample_rate, route = await asyncio.to_thread(_render, body, voice)
        except Exception as exc:
            return {"ok": False, "route": "pocket", "detail": f"{type(exc).__name__}: {exc}"}
        try:
            player = await asyncio.to_thread(_play, audio, sample_rate)
        except Exception as exc:
            return {"ok": False, "route": route, "detail": f"playback failed: {type(exc).__name__}: {exc}"}
    return {
        "ok": True,
        "route": route,
        "detail": f"played via {player} from {sample_rate} Hz",
        "voice": voice_path(voice).stem,
    }


def wav_bytes(samples: Any, sample_rate: int) -> bytes:
    import io

    import numpy as np

    array = samples.detach().cpu().numpy() if hasattr(samples, "detach") else np.asarray(samples)
    array = np.asarray(array, dtype=np.float32).reshape(-1)
    peak = float(np.abs(array).max()) if array.size else 0.0
    if peak > 1.0:
        array = array / peak
    pcm = (np.clip(array, -1.0, 1.0) * 32767.0).astype("<i2")
    fade = min(240, int(pcm.shape[0]) // 4)
    if fade > 0:
        ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
        pcm[:fade] = (pcm[:fade].astype(np.float32) * ramp).astype("<i2")
        pcm[-fade:] = (pcm[-fade:].astype(np.float32) * ramp[::-1]).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(int(sample_rate))
        handle.writeframes(pcm.tobytes())
    return buffer.getvalue()


async def synthesize(text: str, voice: str | None = None) -> dict[str, Any]:
    body = (text or "").strip()
    if not body:
        return {"ok": False, "detail": "text is required"}
    if not available():
        return {"ok": False, "detail": "pocket-tts is not installed"}
    async with _lock:
        try:
            audio, sample_rate, route = await asyncio.to_thread(_render, body, voice)
            data = await asyncio.to_thread(wav_bytes, audio, sample_rate)
        except Exception as exc:
            return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
    return {
        "ok": True,
        "route": route,
        "wav": data,
        "rate": sample_rate,
        "voice": voice_path(voice).stem,
    }


async def speak_async(text: str, voice: str | None = None, rate: int | None = None) -> None:
    try:
        result = await speak(text, voice=voice, rate=rate)
        if not result["ok"]:
            print(f"pocket tts failed: {result['detail']}", file=sys.stderr, flush=True)
    except Exception as exc:
        print(f"pocket tts error: {exc!r}", file=sys.stderr, flush=True)


def status() -> dict[str, Any]:
    path = voice_path()
    return {
        "installed": available(),
        "voice": path.stem,
        "voice_state": str(path),
        "voice_ready": path.is_file(),
        "sample": str(sample_path()),
        "sample_ready": sample_path().is_file(),
        "language": settings.pocket_language,
        "loaded": _model is not None,
        "hinglish": True,
    }


def main() -> int:
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Kyara Pocket TTS")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--build-voice", metavar="SAMPLE")
    parser.add_argument("--name", default=None)
    parser.add_argument("--say", metavar="TEXT")
    parser.add_argument("--voice", default=None)
    args = parser.parse_args()
    if args.status:
        print(json.dumps(status(), indent=2))
        return 0
    if args.build_voice:
        result = build_voice(args.build_voice, args.name)
        print(json.dumps(result, indent=2))
        return 0 if result["ok"] else 1
    if args.say:
        result = asyncio.run(speak(args.say, voice=args.voice))
        print(json.dumps(result, indent=2))
        return 0 if result["ok"] else 1
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
