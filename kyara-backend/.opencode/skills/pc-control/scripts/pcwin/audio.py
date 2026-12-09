from __future__ import annotations

import ctypes
import time
import uuid
from ctypes import (
    POINTER,
    Structure,
    Union,
    byref,
    c_float,
    c_int,
    c_long,
    c_ubyte,
    c_ulong,
    c_ushort,
    c_void_p,
    WINFUNCTYPE,
)
from typing import Any

CLSID_MMDEVICE_ENUMERATOR = "BCDE0395-E52F-467C-8E3D-C4579291692E"
IID_IMMDEVICE_ENUMERATOR = "A95664D2-9614-4F35-A746-DE8DB63617E6"
IID_IAUDIOENDPOINTVOLUME = "5CDF2C82-841E-4546-9722-0CF74078229A"
CLSCTX_INPROC_SERVER = 1
HOSTAPI_ORDER = ("wdm-ks", "wasapi", "directsound", "mme")
SAMPLERATES = (44100, 48000)


class GUID(Structure):
    _fields_ = [
        ("Data1", c_ulong),
        ("Data2", c_ushort),
        ("Data3", c_ushort),
        ("Data4", c_ubyte * 8),
    ]

    def __init__(self, text: str | None = None) -> None:
        super().__init__()
        if text:
            value = uuid.UUID(text)
            self.Data1 = value.time_low
            self.Data2 = value.time_mid
            self.Data3 = value.time_hi_version
            for index, byte in enumerate(value.bytes[8:]):
                self.Data4[index] = byte


def _vtable(pointer: c_void_p) -> Any:
    return ctypes.cast(pointer, POINTER(POINTER(c_void_p))).contents


def _volume_interface() -> c_void_p:
    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx.argtypes = [c_void_p, c_ulong]
    ole32.CoInitializeEx.restype = c_long
    ole32.CoCreateInstance.argtypes = [
        POINTER(GUID),
        c_void_p,
        c_ulong,
        POINTER(GUID),
        POINTER(c_void_p),
    ]
    ole32.CoCreateInstance.restype = c_long
    ole32.CoInitializeEx(None, 0)
    enumerator = c_void_p()
    clsid = GUID(CLSID_MMDEVICE_ENUMERATOR)
    iid = GUID(IID_IMMDEVICE_ENUMERATOR)
    hr = ole32.CoCreateInstance(
        byref(clsid), None, CLSCTX_INPROC_SERVER, byref(iid), byref(enumerator)
    )
    if hr != 0 or not enumerator:
        raise OSError(f"CoCreateInstance failed hr=0x{hr & 0xFFFFFFFF:08X}")
    get_default = WINFUNCTYPE(c_long, c_void_p, c_int, c_int, POINTER(c_void_p))(
        _vtable(enumerator)[4]
    )
    device = c_void_p()
    hr = get_default(enumerator, 0, 1, byref(device))
    if hr != 0 or not device:
        raise OSError(f"GetDefaultAudioEndpoint failed hr=0x{hr & 0xFFFFFFFF:08X}")
    activate = WINFUNCTYPE(
        c_long, c_void_p, POINTER(GUID), c_ulong, c_void_p, POINTER(c_void_p)
    )(_vtable(device)[3])
    volume_iid = GUID(IID_IAUDIOENDPOINTVOLUME)
    volume = c_void_p()
    hr = activate(device, byref(volume_iid), 23, None, byref(volume))
    if hr != 0 or not volume:
        raise OSError(f"Activate(IAudioEndpointVolume) failed hr=0x{hr & 0xFFFFFFFF:08X}")
    return volume


def get_volume() -> float:
    volume = _volume_interface()
    getter = WINFUNCTYPE(c_long, c_void_p, POINTER(c_float))(_vtable(volume)[9])
    level = c_float()
    hr = getter(volume, byref(level))
    if hr != 0:
        raise OSError(f"GetMasterVolumeLevelScalar failed hr=0x{hr & 0xFFFFFFFF:08X}")
    return round(level.value * 100.0, 1)


def set_volume(percent: float) -> float:
    clamped = max(0.0, min(100.0, float(percent)))
    volume = _volume_interface()
    setter = WINFUNCTYPE(c_long, c_void_p, c_float, POINTER(GUID))(_vtable(volume)[7])
    context = GUID()
    hr = setter(volume, c_float(clamped / 100.0), byref(context))
    if hr != 0:
        raise OSError(f"SetMasterVolumeLevelScalar failed hr=0x{hr & 0xFFFFFFFF:08X}")
    return round(clamped, 1)


def get_mute() -> bool:
    volume = _volume_interface()
    getter = WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(_vtable(volume)[15])
    muted = c_int()
    hr = getter(volume, byref(muted))
    if hr != 0:
        raise OSError(f"GetMute failed hr=0x{hr & 0xFFFFFFFF:08X}")
    return bool(muted.value)


def set_mute(muted: bool) -> bool:
    volume = _volume_interface()
    setter = WINFUNCTYPE(c_long, c_void_p, c_int, POINTER(GUID))(_vtable(volume)[14])
    context = GUID()
    hr = setter(volume, c_int(1 if muted else 0), byref(context))
    if hr != 0:
        raise OSError(f"SetMute failed hr=0x{hr & 0xFFFFFFFF:08X}")
    return bool(muted)


def _hostapi_rank(name: str) -> int:
    lowered = name.lower()
    for index, key in enumerate(HOSTAPI_ORDER):
        if key in lowered:
            return index
    return len(HOSTAPI_ORDER)


def _probe(kind: str) -> dict[str, Any] | None:
    import sounddevice as sd

    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    candidates: list[tuple[int, int, str, str]] = []
    for index, device in enumerate(devices):
        channels = (
            device["max_input_channels"]
            if kind == "input"
            else device["max_output_channels"]
        )
        if channels < 1:
            continue
        api = hostapis[device["hostapi"]]["name"]
        candidates.append((_hostapi_rank(api), index, device["name"], api))
    candidates.sort()

    def silent_input(indata: Any, frames: int, _time: Any, _status: Any) -> None:
        return None

    def silent_output(outdata: Any, frames: int, _time: Any, _status: Any) -> None:
        outdata.fill(0)

    for _rank, index, name, api in candidates:
        for rate in SAMPLERATES:
            stream = None
            try:
                if kind == "input":
                    stream = sd.InputStream(
                        device=index, channels=1, samplerate=rate, callback=silent_input
                    )
                else:
                    stream = sd.OutputStream(
                        device=index, channels=1, samplerate=rate, callback=silent_output
                    )
                stream.start()
                time.sleep(0.1)
                stream.stop()
                stream.close()
            except Exception:
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
                continue
            return {"index": index, "name": name, "hostapi": api, "samplerate": rate}
    return None


_INPUT_CACHE: dict[str, Any] | None = None
_OUTPUT_CACHE: dict[str, Any] | None = None


def probe_input() -> dict[str, Any] | None:
    global _INPUT_CACHE
    if _INPUT_CACHE is None:
        _INPUT_CACHE = _probe("input") or {}
    return _INPUT_CACHE or None


def probe_output() -> dict[str, Any] | None:
    global _OUTPUT_CACHE
    if _OUTPUT_CACHE is None:
        _OUTPUT_CACHE = _probe("output") or {}
    return _OUTPUT_CACHE or None
