from __future__ import annotations

import sys
import wave
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import numpy as np

import hinglish
import tts_pocket

OUT = BASE / "voices" / "test"
TEXT = "Namaste, main Kyara hoon. Aaj mera mood bahut accha hai."


def save(samples: np.ndarray, rate: int, dest: Path) -> dict:
    array = np.asarray(samples, dtype=np.float32).reshape(-1)
    peak = float(np.abs(array).max()) if array.size else 0.0
    if peak > 1.0:
        array = array / peak
    pcm = (np.clip(array, -1.0, 1.0) * 32767.0).astype("<i2")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(dest), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(int(rate))
        handle.writeframes(pcm.tobytes())
    with wave.open(str(dest), "rb") as handle:
        frames = handle.getnframes()
        rate_read = handle.getframerate()
    return {
        "path": str(dest),
        "bytes": dest.stat().st_size,
        "seconds": round(frames / rate_read, 2),
        "rate": rate_read,
        "peak": round(float(np.abs(array).max()), 4),
        "rms": round(float(np.sqrt((array**2).mean())), 4),
    }


def main() -> int:
    model = tts_pocket._load_model()
    rate = int(getattr(model, "sample_rate", 24000) or 24000)
    spoken = hinglish.normalize(TEXT)
    print(f"text   : {TEXT}")
    print(f"spoken : {spoken}")
    print(f"rate   : {rate}")
    print()

    custom_state = tts_pocket._state_for(None)
    custom = model.generate_audio(custom_state, spoken)
    custom_arr = custom.detach().cpu().numpy().reshape(-1)
    info_custom = save(custom_arr, rate, OUT / "custom-voice.wav")
    print("custom voice :", info_custom)

    other = BASE / "voices" / "kyara-realvoice-sample.wav"
    alt = model.get_state_for_audio_prompt(str(other), truncate=True)
    alt_audio = model.generate_audio(alt, spoken)
    alt_arr = alt_audio.detach().cpu().numpy().reshape(-1)
    info_alt = save(alt_arr, rate, OUT / "alt-voice.wav")
    print("alt voice    :", info_alt)

    n = min(len(custom_arr), len(alt_arr))
    if n:
        corr = float(np.corrcoef(custom_arr[:n], alt_arr[:n])[0, 1])
        diff = float(np.abs(custom_arr[:n] - alt_arr[:n]).mean())
    else:
        corr, diff = 0.0, 0.0
    print()
    print(f"correlation custom vs alt : {corr:.4f}")
    print(f"mean abs difference       : {diff:.6f}")
    print(f"identical                 : {bool(n and corr > 0.999 and diff < 1e-6)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
