from __future__ import annotations

import json
import sys
import wave
from pathlib import Path

import numpy as np

OUT = Path(__file__).resolve().parent / "out"
REFERENCE = Path(r"C:/Users/HP/Desktop/Kyara AI assistant/Kyara voice-enhanced-v2.wav")


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path)) as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        rate = handle.getframerate()
        raw = handle.readframes(handle.getnframes())
    if width == 2:
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 4:
        data = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        data = np.frombuffer(raw, dtype=np.uint8).astype(np.float32) / 128.0 - 1.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data, rate


def resample(signal: np.ndarray, src: int, dst: int) -> np.ndarray:
    if src == dst:
        return signal
    from math import gcd

    from scipy.signal import resample_poly

    divisor = gcd(int(src), int(dst))
    return resample_poly(signal, int(dst) // divisor, int(src) // divisor).astype(np.float32)


def frames(signal: np.ndarray, size: int, hop: int) -> np.ndarray:
    if len(signal) < size:
        signal = np.pad(signal, (0, size - len(signal)))
    count = 1 + (len(signal) - size) // hop
    index = np.arange(size)[None, :] + hop * np.arange(count)[:, None]
    return signal[index]


def mfcc(signal: np.ndarray, rate: int, count: int = 20) -> np.ndarray:
    from scipy.fftpack import dct

    window = frames(signal, int(0.025 * rate), int(0.010 * rate))
    window = window * np.hamming(window.shape[1])[None, :]
    power = np.abs(np.fft.rfft(window, axis=1)) ** 2
    freqs = np.fft.rfftfreq(window.shape[1], 1.0 / rate)
    low, high = 60.0, min(7600.0, rate / 2.0)
    edges = np.linspace(low, high, 27)
    banks = np.zeros((26, power.shape[1]), dtype=np.float32)
    for index in range(26):
        left, centre, right = edges[index], edges[index + 1], edges[index + 2]
        rising = (freqs - left) / max(centre - left, 1e-6)
        falling = (right - freqs) / max(right - centre, 1e-6)
        banks[index] = np.clip(np.minimum(rising, falling), 0.0, None)
    energies = power @ banks.T
    log = np.log(np.maximum(energies, 1e-10))
    coeffs = dct(log, type=2, axis=1, norm="ortho")[:, :count]
    energy = log.sum(axis=1)
    keep = energy > np.percentile(energy, 40)
    return coeffs[keep] if keep.any() else coeffs


def pitch(signal: np.ndarray, rate: int) -> float:
    window = frames(signal, int(0.040 * rate), int(0.020 * rate))
    window = window - window.mean(axis=1, keepdims=True)
    energy = (window ** 2).sum(axis=1)
    window = window[energy > np.percentile(energy, 50)]
    if not len(window):
        return 0.0
    low = int(rate / 350)
    high = int(rate / 70)
    values = []
    for row in window[:200]:
        corr = np.correlate(row, row, mode="full")[len(row) - 1:]
        if corr[0] <= 0:
            continue
        segment = corr[low:high]
        if not len(segment):
            continue
        peak = int(np.argmax(segment)) + low
        if corr[peak] / corr[0] > 0.3:
            values.append(rate / peak)
    return float(np.median(values)) if values else 0.0


def profile(path: Path) -> dict:
    signal, rate = read_wav(path)
    signal = resample(signal, rate, 16000)
    coeffs = mfcc(signal, 16000)
    return {
        "path": str(path),
        "seconds": round(len(signal) / 16000, 2),
        "peak": round(float(np.abs(signal).max()), 4),
        "rms": round(float(np.sqrt((signal ** 2).mean())), 4),
        "pitch_hz": round(pitch(signal, 16000), 1),
        "mfcc_mean": coeffs.mean(axis=0),
        "mfcc_std": coeffs.std(axis=0),
    }


def similarity(a: dict, b: dict) -> float:
    left = np.concatenate([a["mfcc_mean"], a["mfcc_std"]])
    right = np.concatenate([b["mfcc_mean"], b["mfcc_std"]])
    denominator = np.linalg.norm(left) * np.linalg.norm(right)
    if denominator == 0:
        return 0.0
    return float(np.dot(left, right) / denominator)


def main() -> int:
    if not REFERENCE.is_file():
        print(f"reference missing: {REFERENCE}", file=sys.stderr)
        return 2
    targets = sorted(OUT.glob("*.wav"))
    if not targets:
        print(f"no generated wav files in {OUT}", file=sys.stderr)
        return 2
    reference = profile(REFERENCE)
    print(f"reference: {REFERENCE.name} {reference['seconds']}s pitch {reference['pitch_hz']}Hz")
    print("")
    rows = []
    for target in targets:
        item = profile(target)
        score = similarity(reference, item)
        rows.append(
            {
                "file": target.name,
                "seconds": item["seconds"],
                "peak": item["peak"],
                "rms": item["rms"],
                "pitch_hz": item["pitch_hz"],
                "similarity": round(score, 4),
            }
        )
        print(
            f"{target.name}: {item['seconds']}s peak {item['peak']} rms {item['rms']} "
            f"pitch {item['pitch_hz']}Hz similarity {score:.4f}"
        )
    print("")
    print(json.dumps({"reference_pitch_hz": reference["pitch_hz"], "results": rows}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
