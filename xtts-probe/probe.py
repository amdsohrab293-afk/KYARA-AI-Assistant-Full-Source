from __future__ import annotations

import sys
import wave
from pathlib import Path

OUT = Path(__file__).resolve().parent / "out"
REFERENCE = Path(r"C:/Users/HP/Desktop/Kyara AI assistant/Kyara voice-enhanced-v2.wav")

SENTENCES = [
    ("s1", "Hello, main Kyara hoon. How can I help you?"),
    ("s2", "Aap tension mat lo, I'll handle everything."),
    ("s3", "That's a great idea! Chalo, let's do it."),
]


def patch_torchaudio() -> None:
    """Bypass torchcodec, whose DLL cannot load against torch 2.15 on this machine.

    torchaudio 2.11 routes load/save through torchcodec, which raises
    OSError: Could not load this library: libtorchcodec_core4.dll.
    soundfile reads and writes the same WAV data without that dependency.
    """
    import numpy as np
    import soundfile as sf
    import torch
    import torchaudio

    def load(uri, frame_offset=0, num_frames=-1, normalize=True, channels_first=True, **kwargs):
        data, rate = sf.read(str(uri), dtype="float32", always_2d=True)
        if frame_offset:
            data = data[frame_offset:]
        if num_frames and num_frames > 0:
            data = data[:num_frames]
        tensor = torch.from_numpy(np.ascontiguousarray(data.T))
        if not channels_first:
            tensor = tensor.T
        return tensor, int(rate)

    def save(uri, src, sample_rate, channels_first=True, **kwargs):
        array = src.detach().cpu().numpy() if hasattr(src, "detach") else np.asarray(src)
        if array.ndim == 2 and channels_first:
            array = array.T
        sf.write(str(uri), array, int(sample_rate))

    torchaudio.load = load
    torchaudio.save = save
    print("patched torchaudio.load/save to soundfile (torchcodec bypassed)")


def main() -> int:
    patch_torchaudio()
    try:
        from TTS.api import TTS
    except Exception as exc:
        print(f"BLOCKED: coqui-tts not importable: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    if not REFERENCE.is_file():
        print(f"BLOCKED: reference missing: {REFERENCE}", file=sys.stderr)
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    print(f"reference: {REFERENCE}")
    tts = TTS("tts_models/multilingual/multi-dataset/xtts_v2")
    print(f"model loaded: {tts.synthesizer.tts_model.__class__.__name__}")
    failures = 0
    for name, text in SENTENCES:
        dest = OUT / f"{name}-xtts.wav"
        try:
            tts.tts_to_file(
                text=text,
                speaker_wav=str(REFERENCE),
                language="hi",
                file_path=str(dest),
            )
        except Exception as exc:
            print(f"FAIL {name}: {type(exc).__name__}: {exc}", file=sys.stderr)
            failures += 1
            continue
        with wave.open(str(dest)) as handle:
            frames = handle.getnframes()
            rate = handle.getframerate()
            channels = handle.getnchannels()
            width = handle.getsampwidth()
        seconds = round(frames / rate, 2) if rate else 0.0
        size = dest.stat().st_size
        print(f"OK {name}: {dest} {seconds}s {channels}ch {width * 8}bit {rate}Hz {size} bytes")
        if seconds < 0.5 or size < 8000:
            print(f"FAIL {name}: output too short or too small", file=sys.stderr)
            failures += 1
    print(f"done: {len(SENTENCES) - failures}/{len(SENTENCES)} generated")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
