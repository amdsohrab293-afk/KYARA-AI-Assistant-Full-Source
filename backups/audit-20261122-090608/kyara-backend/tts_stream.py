from __future__ import annotations

import asyncio
import re
import subprocess
import sys
import time
from typing import Any

from config import settings

_SENTENCE_RE = re.compile(r"[^.!?।\n]+[.!?।]?")

_SPEECH_LOCK = asyncio.Lock()
_GENERATION = 0


def stop() -> int:
    """Cancel any in-flight speech; later chunks see a stale generation."""
    global _GENERATION
    _GENERATION += 1
    return _GENERATION


def generation() -> int:
    return _GENERATION


def sentences(text: str, limit: int = 160) -> list[str]:
    """Split into ordered speakable chunks, never exceeding `limit` characters."""
    body = " ".join((text or "").split())
    if not body:
        return []
    out: list[str] = []
    for raw in _SENTENCE_RE.findall(body):
        piece = raw.strip()
        if not piece:
            continue
        while len(piece) > limit:
            cut = piece.rfind(" ", 0, limit)
            cut = limit if cut <= 0 else cut
            out.append(piece[:cut].strip())
            piece = piece[cut:].strip()
        if piece:
            out.append(piece)
    return out


def _sapi_sync(text: str, rate: int = 0) -> dict[str, Any]:
    script = (
        "Add-Type -AssemblyName System.Speech;"
        "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        f"$s.Rate={int(rate)};"
        f"$s.Speak([Console]::In.ReadToEnd())"
    )
    try:
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            input=text,
            capture_output=True,
            text=True,
            timeout=max(5.0, settings.tts_chunk_timeout * 2),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "route": "sapi", "detail": f"{type(exc).__name__}: {exc}"}
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()[-300:]
        return {"ok": False, "route": "sapi", "detail": detail or f"exit {completed.returncode}"}
    return {"ok": True, "route": "sapi", "detail": "spoken via SAPI"}


async def sapi(text: str, rate: int = 0) -> dict[str, Any]:
    return await asyncio.to_thread(_sapi_sync, text, rate)


async def _synth_chunk(text: str, voice: str | None) -> tuple[Any, int] | None:
    import tts_pocket

    def render() -> tuple[Any, int]:
        import numpy as np

        import hinglish

        model = tts_pocket._load_model()
        state = tts_pocket._state_for(voice)
        spoken = hinglish.normalize(text)
        audio = model.generate_audio(state, spoken)
        array = audio.detach().cpu().numpy() if hasattr(audio, "detach") else np.asarray(audio)
        array = np.asarray(array, dtype=np.float32).reshape(-1)
        rate = int(getattr(model, "sample_rate", 24000) or 24000)
        return array, rate

    try:
        return await asyncio.wait_for(asyncio.to_thread(render), timeout=settings.tts_chunk_timeout)
    except (asyncio.TimeoutError, Exception):
        return None


async def speak_progressive(text: str, voice: str | None = None) -> dict[str, Any]:
    """Synthesise and play sentence by sentence, in order, starting at the first chunk."""
    import tts_pocket

    pieces = sentences(text, settings.tts_chunk_chars)
    if not pieces:
        return {"ok": False, "route": "none", "detail": "text is required"}
    if not tts_pocket.available():
        return await sapi(text)

    started = time.monotonic()
    token = _GENERATION
    played = 0
    first_audio_ms: float | None = None
    for piece in pieces:
        if token != _GENERATION:
            return {
                "ok": played > 0,
                "route": "pocket",
                "detail": f"interrupted after {played}/{len(pieces)} chunks",
                "chunks": played,
                "first_audio_ms": first_audio_ms,
                "interrupted": True,
            }
        if time.monotonic() - started > settings.tts_total_timeout:
            return {
                "ok": played > 0,
                "route": "pocket",
                "detail": f"stopped after {played}/{len(pieces)} chunks at the total budget",
                "chunks": played,
                "first_audio_ms": first_audio_ms,
            }
        rendered = await _synth_chunk(piece, voice)
        if rendered is None:
            if played == 0:
                return await sapi(text)
            break
        wav, rate = rendered
        if first_audio_ms is None:
            first_audio_ms = round((time.monotonic() - started) * 1000.0, 1)
        try:
            await asyncio.to_thread(tts_pocket._play, wav, rate)
        except Exception as exc:
            return {
                "ok": played > 0,
                "route": "pocket",
                "detail": f"playback failed: {type(exc).__name__}: {exc}",
                "chunks": played,
                "first_audio_ms": first_audio_ms,
            }
        played += 1
    return {
        "ok": played > 0,
        "route": "pocket",
        "detail": f"played {played}/{len(pieces)} chunks progressively",
        "chunks": played,
        "first_audio_ms": first_audio_ms,
        "total_ms": round((time.monotonic() - started) * 1000.0, 1),
    }


async def speak_fast(text: str, voice: str | None = None) -> dict[str, Any]:
    """Progressive pocket synthesis with a bounded budget and SAPI fallback."""
    engine = (settings.tts_engine or "").strip().lower()
    if engine != "pocket":
        import tts

        return await tts.speak(text, voice=voice)
    try:
        return await asyncio.wait_for(
            speak_progressive(text, voice), timeout=settings.tts_total_timeout + 5.0
        )
    except asyncio.TimeoutError:
        return await sapi(text)
    except Exception as exc:
        return {"ok": False, "route": "pocket", "detail": f"{type(exc).__name__}: {exc}"}


async def speak_async(text: str, voice: str | None = None) -> None:
    """Speak under a lock so two replies can never overlap."""
    try:
        async with _SPEECH_LOCK:
            result = await speak_fast(text, voice)
        if not result.get("ok"):
            print(f"tts failed: {result.get('detail')}", file=sys.stderr, flush=True)
    except Exception as exc:
        print(f"tts error: {exc!r}", file=sys.stderr, flush=True)
