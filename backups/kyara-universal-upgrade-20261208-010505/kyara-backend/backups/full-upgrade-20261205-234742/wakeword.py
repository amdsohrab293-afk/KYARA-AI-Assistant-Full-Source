from __future__ import annotations

import asyncio
import json
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import sounddevice as sd

from config import BASE_DIR, settings

TARGET_RATE = 16000
WAKE_ALIASES = {
    "kyara",
    "kiara",
    "kayara",
    "kyra",
    "ciara",
    "kiera",
    "keira",
    "tiara",
    "clara",
    "kierra",
    "chiara",
}
MODEL_DIR = BASE_DIR / "models" / "vosk-model-small-en-us-0.15"

HOSTAPI_ORDER = ("wasapi", "directsound", "mme", "wdm-ks")


def _rank_hostapi(name: str) -> int:
    low = (name or "").lower()
    for index, key in enumerate(HOSTAPI_ORDER):
        if key in low:
            return index
    return len(HOSTAPI_ORDER)


def list_devices() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for index, device in enumerate(sd.query_devices()):
        if device["max_input_channels"] < 1:
            continue
        hostapi = sd.query_hostapis(device["hostapi"])["name"]
        rows.append(
            {
                "index": index,
                "name": device["name"],
                "hostapi": hostapi,
                "channels": device["max_input_channels"],
                "samplerate": device["default_samplerate"],
            }
        )
    return rows


def resolve_device(preferred: int = -1) -> dict[str, Any]:
    devices = list_devices()
    if preferred >= 0:
        for row in devices:
            if row["index"] == preferred:
                return row
        raise RuntimeError(f"input device {preferred} not found")
    if not devices:
        raise RuntimeError("no input devices found")

    # Priority order:
    # 1. Microphone device on shared-mode Host API (WASAPI first, then DirectSound, MME, last WDM-KS)
    # 2. Any other input device on preferred Host API
    ranked = sorted(
        devices,
        key=lambda d: (
            0 if "microphone" in d["name"].lower() else 1,
            _rank_hostapi(d["hostapi"]),
            d["index"],
        ),
    )
    return ranked[0]


class Resampler:
    def __init__(self, source_rate: int, target_rate: int = TARGET_RATE) -> None:
        from math import gcd

        divisor = gcd(int(source_rate), int(target_rate))
        self.up = int(target_rate) // divisor
        self.down = int(source_rate) // divisor
        self.carry = np.zeros(0, dtype=np.float32)

    def reset(self) -> None:
        self.carry = np.zeros(0, dtype=np.float32)

    def push(self, block: np.ndarray) -> bytes:
        from scipy.signal import resample_poly

        samples = np.asarray(block, dtype=np.float32).reshape(-1)
        if samples.size == 0:
            return b""
        merged = np.concatenate([self.carry, samples])
        usable = (merged.size // self.down) * self.down
        if usable == 0:
            self.carry = merged
            return b""
        self.carry = merged[usable:]
        resampled = resample_poly(merged[:usable], self.up, self.down)
        clipped = np.clip(resampled, -1.0, 1.0)
        return (clipped * 32767.0).astype(np.int16).tobytes()


class Capture:
    def __init__(self, device: int, samplerate: int, blocksize: int = 1600) -> None:
        self.device = device
        self.samplerate = samplerate
        self.blocksize = blocksize
        self.queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=300)
        self.frames = 0
        self.peak = 0.0
        self.stream: sd.InputStream | None = None
        self._init_stream()

    def _init_stream(self) -> None:
        # Try mono first; fall back to stereo if the driver requires native channels
        try:
            self.stream = sd.InputStream(
                device=self.device,
                channels=1,
                samplerate=self.samplerate,
                dtype="int16",
                blocksize=self.blocksize,
                callback=self._callback,
            )
        except Exception:
            self.stream = sd.InputStream(
                device=self.device,
                channels=2,
                samplerate=self.samplerate,
                dtype="int16",
                blocksize=self.blocksize,
                callback=self._callback,
            )

    def _callback(self, indata, frames, time_info, status) -> None:
        if indata.ndim > 1:
            block = np.array(indata[:, 0], dtype=np.int16, copy=True)
        else:
            block = np.array(indata, dtype=np.int16, copy=True)
        self.frames += frames
        if block.size:
            self.peak = max(self.peak, float(np.abs(block).max()) / 32768.0)
        try:
            self.queue.put_nowait(block)
        except queue.Full:
            pass

    def start(self) -> None:
        if self.stream is not None:
            self.stream.start()

    def stop(self) -> None:
        if self.stream is not None:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None

    def drain(self) -> list[np.ndarray]:
        blocks: list[np.ndarray] = []
        while True:
            try:
                blocks.append(self.queue.get_nowait())
            except queue.Empty:
                return blocks

    def flush(self) -> None:
        """Discard all queued audio blocks (e.g., after Kyara speaks or when resetting)."""
        while not self.queue.empty():
            try:
                self.queue.get_nowait()
            except queue.Empty:
                break


def load_model(path: Path):
    import vosk

    if not path.is_dir():
        raise RuntimeError(
            f"vosk model not found at {path}. Download vosk-model-small-en-us-0.15 into {path.parent}."
        )
    vosk.SetLogLevel(-1)
    return vosk.Model(str(path))


def normalise(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum() or ch.isspace()).strip()


def has_wake(text: str) -> bool:
    return any(word in WAKE_ALIASES for word in normalise(text).split())


def strip_wake(text: str) -> str:
    words = normalise(text).split()
    kept = [word for word in words if word not in WAKE_ALIASES]
    return " ".join(kept).strip()


async def ask_backend(text: str) -> dict[str, Any]:
    import httpx

    payload = {"message": text, "session": "wake", "speak": True}
    timeout = httpx.Timeout(connect=5.0, read=float(settings.timeout) + 60.0, write=30.0, pool=5.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(f"{settings.backend_url}/api/chat", json=payload)
        if response.status_code != 200:
            return {"reply": "", "error": f"backend HTTP {response.status_code}"}
        return response.json()


def listen(once: bool = False, device: int = -1, max_seconds: int = 12) -> int:
    import vosk

    model = load_model(MODEL_DIR)
    chosen = resolve_device(device)
    samplerate = int(chosen["samplerate"]) or 44100
    capture = Capture(chosen["index"], samplerate)
    resampler = Resampler(samplerate)
    rec = vosk.KaldiRecognizer(model, TARGET_RATE)
    print(
        f"listening on device {chosen['index']} {chosen['name']} ({chosen['hostapi']}) at {samplerate} Hz",
        flush=True,
    )
    capture.start()
    armed = False
    deadline = 0.0

    is_dispatching = False
    dispatch_reply: str | None = None
    dispatch_error: str | None = None
    done_event = threading.Event()

    def _worker(command_text: str) -> None:
        nonlocal is_dispatching, dispatch_reply, dispatch_error
        try:
            res = asyncio.run(ask_backend(command_text))
            dispatch_reply = res.get("reply") or ""
            dispatch_error = res.get("error") or ""
        except Exception as exc:
            dispatch_reply = ""
            dispatch_error = str(exc)
        finally:
            is_dispatching = False
            done_event.set()

    try:
        while True:
            # Check if an asynchronous backend call completed
            if done_event.is_set():
                done_event.clear()
                reply_text = dispatch_reply or dispatch_error or "done"
                print(f"reply: {reply_text}", flush=True)
                if once:
                    return 0
                # Discard any audio captured while Kyara was speaking/processing
                capture.flush()
                resampler.reset()
                rec = vosk.KaldiRecognizer(model, TARGET_RATE)
                armed = False
                continue

            blocks = capture.drain()
            if not blocks:
                time.sleep(0.02)
                continue

            # When waiting for Kyara's reply/TTS, continuously discard audio frames
            # so the queue stays fresh and Kyara does not transcribe her own voice
            if is_dispatching:
                continue

            for block in blocks:
                pcm = resampler.push(block)
                if not pcm:
                    continue

                if rec.AcceptWaveform(pcm):
                    res_text = json.loads(rec.Result()).get("text", "")
                    if armed or has_wake(res_text):
                        command = strip_wake(res_text)
                        if command:
                            print(f"command: {command}", flush=True)
                            is_dispatching = True
                            threading.Thread(target=_worker, args=(command,), daemon=True).start()
                            armed = False
                            break
                        else:
                            # User only said the wake alias (e.g. "Kiara") and paused
                            if not armed:
                                armed = True
                                deadline = time.time() + max_seconds
                                print("wake word detected, listening for command...", flush=True)
                else:
                    part_text = json.loads(rec.PartialResult()).get("partial", "")
                    if not armed and has_wake(part_text):
                        armed = True
                        deadline = time.time() + max_seconds
                        print("wake word detected", flush=True)

                if armed and time.time() > deadline:
                    final_text = json.loads(rec.FinalResult()).get("text", "")
                    command = strip_wake(final_text)
                    if command:
                        print(f"command: {command}", flush=True)
                        is_dispatching = True
                        threading.Thread(target=_worker, args=(command,), daemon=True).start()
                    else:
                        print("command window expired, standing by", flush=True)
                    armed = False
                    rec = vosk.KaldiRecognizer(model, TARGET_RATE)
                    break
    finally:
        capture.stop()
    return 0


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Kyara wake word listener")
    parser.add_argument("--once", action="store_true", help="handle one command and exit")
    parser.add_argument("--device", type=int, default=-1, help="input device index")
    parser.add_argument("--list-devices", action="store_true", help="print input devices and exit")
    parser.add_argument("--dry-run", action="store_true", help="resolve device and model, then exit")
    parser.add_argument("--max-seconds", type=int, default=12, help="command capture window")
    args = parser.parse_args()
    if args.list_devices:
        for row in list_devices():
            print(json.dumps(row))
        return 0
    if args.dry_run:
        chosen = resolve_device(args.device)
        print(json.dumps({"device": chosen, "model": str(MODEL_DIR), "model_present": MODEL_DIR.is_dir()}, indent=2))
        return 0
    try:
        return listen(once=args.once, device=args.device, max_seconds=args.max_seconds)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
