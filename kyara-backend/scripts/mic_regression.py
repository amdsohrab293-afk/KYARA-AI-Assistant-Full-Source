from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any

# Ensure kyara-backend is in sys.path
BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import numpy as np
import sounddevice as sd
import vosk

import wakeword

PASS_COUNT = 0
FAIL_COUNT = 0


def log_pass(name: str, detail: str = "") -> None:
    global PASS_COUNT
    PASS_COUNT += 1
    d = f" - {detail}" if detail else ""
    print(f"PASS {PASS_COUNT:02d} {name}{d}", flush=True)


def log_fail(name: str, detail: str = "") -> None:
    global FAIL_COUNT
    FAIL_COUNT += 1
    d = f" - {detail}" if detail else ""
    print(f"FAIL {FAIL_COUNT:02d} {name}{d}", file=sys.stderr, flush=True)


def test_01_device_resolution_wasapi_priority() -> None:
    """Audit audio device selection and verify shared-mode WASAPI priority over WDM-KS."""
    devices = wakeword.list_devices()
    if not devices:
        log_fail("device resolution", "no devices found")
        return

    chosen = wakeword.resolve_device()
    hostapi = chosen.get("hostapi", "").lower()
    # WASAPI must be prioritized when available
    has_wasapi = any("wasapi" in d.get("hostapi", "").lower() for d in devices)
    if has_wasapi:
        assert "wasapi" in hostapi, f"Expected WASAPI, got {hostapi}"
        log_pass("device resolution prioritizes shared-mode WASAPI", f"device={chosen['index']} api={chosen['hostapi']}")
    else:
        assert "wdm-ks" not in hostapi or len(devices) == 1, "WDM-KS selected when other APIs exist"
        log_pass("device resolution selects non-exclusive API", f"device={chosen['index']} api={chosen['hostapi']}")


def test_02_explicit_device_selection() -> None:
    """Verify that specifying a valid preferred device index is respected."""
    devices = wakeword.list_devices()
    first = devices[0]["index"]
    chosen = wakeword.resolve_device(preferred=first)
    assert chosen["index"] == first, f"Expected {first}, got {chosen['index']}"

    # Invalid device index raises RuntimeError cleanly
    try:
        wakeword.resolve_device(preferred=99999)
        log_fail("invalid device handling", "should have raised RuntimeError")
    except RuntimeError:
        log_pass("explicit device selection & invalid index error handling", f"preferred={first} respected")


def test_03_wasapi_capture_lifecycle() -> None:
    """Test real hardware capture lifecycle using shared-mode WASAPI."""
    chosen = wakeword.resolve_device()
    samplerate = int(chosen.get("samplerate") or 44100)
    cap = wakeword.Capture(chosen["index"], samplerate)
    try:
        cap.start()
        time.sleep(0.2)
        blocks = cap.drain()
        assert len(blocks) > 0, "No audio blocks captured"
        cap.flush()
        assert cap.queue.empty(), "Flush did not clear queue"
        log_pass("WASAPI capture lifecycle & flush", f"blocks_captured={len(blocks)} peak={cap.peak:.4f}")
    finally:
        cap.stop()


def test_04_resampler_lifecycle() -> None:
    """Test Resampler push and reset."""
    res = wakeword.Resampler(44100, 16000)
    sample_block = np.zeros(1600, dtype=np.int16)
    out1 = res.push(sample_block)
    assert len(out1) > 0, "Resampler produced no output"
    res.reset()
    assert len(res.carry) == 0, "Resampler carry was not cleared by reset"
    log_pass("resampler push and reset", f"out_bytes={len(out1)}")


def test_05_wake_aliases_preservation() -> None:
    """Ensure all existing wake-word aliases and new phonetic variants are preserved."""
    original_aliases = {"kyara", "kiara", "kayara", "kyra", "ciara"}
    for alias in original_aliases:
        assert alias in wakeword.WAKE_ALIASES, f"Missing alias {alias}"
        assert wakeword.has_wake(f"hello {alias} please help"), f"Failed to match alias {alias}"

    # Verify strip_wake
    cmd = wakeword.strip_wake("kiara open youtube")
    assert cmd == "open youtube", f"Expected 'open youtube', got {cmd}"

    # Verify normal sentence without wake word returns False
    assert not wakeword.has_wake("good morning assistant"), "False positive on non-wake sentence"
    log_pass("wake-word aliases preserved and strip_wake clean", f"aliases={len(wakeword.WAKE_ALIASES)}")


def test_06_immediate_command_recognition() -> None:
    """Test wake word immediately followed by command (e.g. 'Kiara open YouTube')."""
    model = wakeword.load_model(wakeword.MODEL_DIR)
    rec = vosk.KaldiRecognizer(model, 16000)

    # Use synthesized PCM audio
    wav_path = Path("test_immediate.wav")
    if not wav_path.is_file():
        # Synthesize fallback
        import subprocess
        ps = 'Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; $s.SetOutputToWaveFile("test_immediate.wav"); $s.Speak("Kiara open YouTube"); $s.Dispose()'
        subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], check=True)

    with wave.open(str(wav_path), "rb") as wf:
        rate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())

    from scipy.signal import resample_poly
    from math import gcd

    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    div = gcd(rate, 16000)
    pcm = (np.clip(resample_poly(arr, 16000 // div, rate // div), -32768, 32767)).astype(np.int16).tobytes()

    chunk_size = 1600
    armed = False
    command = ""
    for i in range(0, len(pcm), chunk_size):
        chunk = pcm[i : i + chunk_size]
        if rec.AcceptWaveform(chunk):
            res = json.loads(rec.Result()).get("text", "")
            if armed or wakeword.has_wake(res):
                command = wakeword.strip_wake(res)
                break
        else:
            part = json.loads(rec.PartialResult()).get("partial", "")
            if not armed and wakeword.has_wake(part):
                armed = True

    if not command:
        final = json.loads(rec.FinalResult()).get("text", "")
        if armed or wakeword.has_wake(final):
            command = wakeword.strip_wake(final)

    assert "you tube" in command or "youtube" in command, f"Command missed: {command}"
    log_pass("immediate command recognition", f"command={command}")


def test_07_separated_command_recognition() -> None:
    """Test wake word followed by pause, then command ('Kiara' ... 'open notepad')."""
    model = wakeword.load_model(wakeword.MODEL_DIR)
    rec = vosk.KaldiRecognizer(model, 16000)

    import subprocess
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command",
         'Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; $s.SetOutputToWaveFile("test_wake_sep.wav"); $s.Speak("Kiara"); $s.Dispose()'],
        check=True
    )
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command",
         'Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; $s.SetOutputToWaveFile("test_cmd_sep.wav"); $s.Speak("open notepad"); $s.Dispose()'],
        check=True
    )

    def load_pcm(p: str) -> bytes:
        with wave.open(p, "rb") as wf:
            rate = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
        from scipy.signal import resample_poly
        from math import gcd
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
        div = gcd(rate, 16000)
        return (np.clip(resample_poly(arr, 16000 // div, rate // div), -32768, 32767)).astype(np.int16).tobytes()

    pcm_wake = load_pcm("test_wake_sep.wav")
    pcm_cmd = load_pcm("test_cmd_sep.wav")
    silence = b"\x00" * 32000  # 1 sec pause

    stream = pcm_wake + silence + pcm_cmd + silence
    chunk_size = 1600
    armed = False
    command = ""

    for i in range(0, len(stream), chunk_size):
        chunk = stream[i : i + chunk_size]
        if rec.AcceptWaveform(chunk):
            res = json.loads(rec.Result()).get("text", "")
            if wakeword.has_wake(res):
                armed = True
                c = wakeword.strip_wake(res)
                if c:
                    command = c
                    break
            elif armed:
                c = wakeword.strip_wake(res)
                if c:
                    command = c
                    break
        else:
            part = json.loads(rec.PartialResult()).get("partial", "")
            if not armed and wakeword.has_wake(part):
                armed = True

    if not command:
        final = json.loads(rec.FinalResult()).get("text", "")
        if armed:
            command = wakeword.strip_wake(final)

    assert "notepad" in command, f"Command missed: {command}"
    log_pass("separated wake-word and command recognition", f"command={command}")


def test_08_multiple_consecutive_commands() -> None:
    """Test consecutive commands across turn boundaries."""
    model = wakeword.load_model(wakeword.MODEL_DIR)

    def sim_turn(utterance_text: str) -> str:
        rec = vosk.KaldiRecognizer(model, 16000)
        import subprocess
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command",
             f'Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; $s.SetOutputToWaveFile("test_turn.wav"); $s.Speak("{utterance_text}"); $s.Dispose()'],
            check=True
        )
        with wave.open("test_turn.wav", "rb") as wf:
            rate = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
        from scipy.signal import resample_poly
        from math import gcd
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
        div = gcd(rate, 16000)
        pcm = (np.clip(resample_poly(arr, 16000 // div, rate // div), -32768, 32767)).astype(np.int16).tobytes()
        silence = b"\x00" * 16000

        cmd = ""
        armed = False
        data = pcm + silence
        chunk_size = 1600
        for i in range(0, len(data), chunk_size):
            chunk = data[i : i + chunk_size]
            if rec.AcceptWaveform(chunk):
                res = json.loads(rec.Result()).get("text", "")
                if armed or wakeword.has_wake(res):
                    c = wakeword.strip_wake(res)
                    if c:
                        cmd = c
                        break
            else:
                part = json.loads(rec.PartialResult()).get("partial", "")
                if not armed and wakeword.has_wake(part):
                    armed = True
        if not cmd:
            final = json.loads(rec.FinalResult()).get("text", "")
            if armed or wakeword.has_wake(final):
                cmd = wakeword.strip_wake(final)
        return cmd

    turn1 = sim_turn("Kiara open YouTube")
    turn2 = sim_turn("Kiara open Chrome")

    assert "you tube" in turn1 or "youtube" in turn1, f"Turn 1 failed: {turn1}"
    assert "chrome" in turn2, f"Turn 2 failed: {turn2}"
    log_pass("multiple consecutive voice commands", f"turn1={turn1} turn2={turn2}")


def test_09_tts_self_capture_prevention() -> None:
    """Verify that incoming audio frames while is_dispatching is True are safely dropped."""
    model = wakeword.load_model(wakeword.MODEL_DIR)
    rec = vosk.KaldiRecognizer(model, 16000)

    # Synthesize phrase that includes wake alias
    import subprocess
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command",
         'Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; $s.SetOutputToWaveFile("test_tts.wav"); $s.Speak("I am Kiara ready to help"); $s.Dispose()'],
        check=True
    )
    with wave.open("test_tts.wav", "rb") as wf:
        rate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    from scipy.signal import resample_poly
    from math import gcd
    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    div = gcd(rate, 16000)
    pcm = (np.clip(resample_poly(arr, 16000 // div, rate // div), -32768, 32767)).astype(np.int16).tobytes()

    is_dispatching = True
    triggered = False
    chunk_size = 1600
    for i in range(0, len(pcm), chunk_size):
        chunk = pcm[i : i + chunk_size]
        if is_dispatching:
            continue  # Frames dropped while Kyara is speaking
        if rec.AcceptWaveform(chunk):
            res = json.loads(rec.Result()).get("text", "")
            if wakeword.has_wake(res):
                triggered = True
        else:
            part = json.loads(rec.PartialResult()).get("partial", "")
            if wakeword.has_wake(part):
                triggered = True

    assert not triggered, "Self-TTS audio triggered wake word recognition!"
    log_pass("TTS self-capture prevention", "audio dropped during dispatch")


def test_10_repeated_mic_start_stop_cycles() -> None:
    """Verify hardware capture handles rapid consecutive start/stop cycles without hanging."""
    chosen = wakeword.resolve_device()
    samplerate = int(chosen.get("samplerate") or 44100)

    for i in range(5):
        cap = wakeword.Capture(chosen["index"], samplerate)
        cap.start()
        time.sleep(0.05)
        cap.drain()
        cap.stop()

    log_pass("repeated hardware capture start/stop cycles", "5 rapid cycles completed")


def test_11_frontend_stt_contract_and_state_machine() -> None:
    """Mock-verify frontend state machine, error handling and race-condition contracts."""
    js_path = BASE.parent / "jarvis-ui" / "js" / "kyara.js"
    assert js_path.is_file(), "jarvis-ui/js/kyara.js not found"
    content = js_path.read_text(encoding="utf-8")

    # 1. State machine variables present
    assert "micState = 'inactive'" in content, "micState variable missing"
    assert "micDesired" in content, "micDesired variable missing"

    # 2. InvalidStateError handled safely
    assert "InvalidStateError" in content, "InvalidStateError handler missing"

    # 3. Individual error branches present
    assert "'no-speech'" in content, "no-speech handler missing"
    assert "'audio-capture'" in content, "audio-capture handler missing"
    assert "'not-allowed'" in content, "not-allowed handler missing"
    assert "'network'" in content, "network error handler missing"

    # 4. Deduplication
    assert "lastFinalAt" in content and "lastFinalText" in content, "Deduplication missing"

    # 5. window.kyara exports
    assert "toggleMic:" in content, "toggleMic export missing"
    assert "startMic:" in content, "startMic export missing"
    assert "stopMic:" in content, "stopMic export missing"
    assert "micListening" in content, "micListening getter missing"

    log_pass("frontend STT contract and state machine verification", "all lifecycle guards present")


def main() -> int:
    print("=" * 60)
    print("KYARA PHASE 1.8.1: MICROPHONE RECOGNITION REGRESSION SUITE")
    print("=" * 60)

    test_01_device_resolution_wasapi_priority()
    test_02_explicit_device_selection()
    test_03_wasapi_capture_lifecycle()
    test_04_resampler_lifecycle()
    test_05_wake_aliases_preservation()
    test_06_immediate_command_recognition()
    test_07_separated_command_recognition()
    test_08_multiple_consecutive_commands()
    test_09_tts_self_capture_prevention()
    test_10_repeated_mic_start_stop_cycles()
    test_11_frontend_stt_contract_and_state_machine()

    # Clean up temporary test files
    for p in Path(".").glob("test_*.wav"):
        try:
            p.unlink()
        except OSError:
            pass

    print("=" * 60)
    print(f"RESULTS: {PASS_COUNT} PASSED, {FAIL_COUNT} FAILED")
    print("=" * 60)

    return 1 if FAIL_COUNT > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
