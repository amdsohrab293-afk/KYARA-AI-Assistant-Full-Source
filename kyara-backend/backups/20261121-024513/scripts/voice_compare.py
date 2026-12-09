from __future__ import annotations

import sys
import wave
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import hinglish
import tts_pocket

OUT = BASE / "voices" / "test"
SAMPLE = BASE / "voices" / "kyara-realvoice-sample.wav"
MULTI = BASE / "voices" / "models" / "multilingual.yaml"

SENTENCES = [
    ("s1", "Hello, main Kyara hoon. How can I help you?"),
    ("s2", "Aap kya kar rahe hain? Let me help you."),
    ("s3", "Mujhe samajh aa gaya. I will handle it."),
]


def write_wav(samples: np.ndarray, rate: int, dest: Path) -> None:
    array = np.asarray(samples, dtype=np.float32).reshape(-1)
    peak = float(np.abs(array).max()) if array.size else 0.0
    if peak > 1.0:
        array = array / peak
    pcm = (np.clip(array, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(dest), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(int(rate))
        handle.writeframes(pcm.tobytes())


def stats(samples: np.ndarray, rate: int) -> dict:
    array = np.asarray(samples, dtype=np.float32).reshape(-1)
    frame = int(0.05 * rate)
    count = max(1, len(array) // frame)
    energy = np.array(
        [float(np.sqrt((array[i * frame : (i + 1) * frame] ** 2).mean())) for i in range(count)]
    )
    return {
        "sec": round(len(array) / rate, 2),
        "peak": round(float(np.abs(array).max()), 3),
        "rms": round(float(np.sqrt((array**2).mean())), 4),
        "active_pct": round(100 * float((energy > 0.01).mean()), 1),
    }


def render(model, state, text: str) -> np.ndarray:
    audio = model.generate_audio(state, text)
    return audio.detach().cpu().numpy().reshape(-1)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    if not SAMPLE.is_file():
        print(f"missing sample: {SAMPLE}")
        return 1
    from pocket_tts import TTSModel

    print("loading english model")
    eng = TTSModel.load_model(language="english")
    eng_state = eng.get_state_for_audio_prompt(str(SAMPLE))
    print("loading multilingual model")
    multi = TTSModel.load_model(config=str(MULTI))
    multi_state = multi.get_state_for_audio_prompt(str(SAMPLE))

    rows = []
    for tag, text in SENTENCES:
        spoken = hinglish.normalize(text)
        for label, model, state in (
            ("english", eng, eng_state),
            ("multilingual", multi, multi_state),
        ):
            audio = render(model, state, spoken)
            dest = OUT / f"{tag}-{label}.wav"
            write_wav(audio, 24000, dest)
            info = stats(audio, 24000)
            rows.append((tag, label, spoken, info, dest))
            print(
                f"{tag} {label:12s} {info['sec']:5.2f}s peak={info['peak']:.3f} "
                f"rms={info['rms']:.4f} active={info['active_pct']:5.1f}% -> {dest.name}"
            )
    print("")
    print("spoken forms:")
    for tag, text in SENTENCES:
        print(f"  {tag}: {hinglish.normalize(text)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
