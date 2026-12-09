"""Lightweight system monitor: battery, storage and connectivity.

Runs as a daemon thread started at app startup. On battery thresholds it
notifies through three channels: a Windows toast (pc_notify), the natural
spoken line via TTS, and a `system` event on the kyara-ui task-event stream
(the UI shows a toast). Fires each threshold once per discharge cycle.
"""

from __future__ import annotations

import ctypes
import shutil
import socket
import time
from typing import Any

from task_engine import engine

UI_SESSION = "kyara-ui"
CHECK_INTERVAL = 60.0
BATTERY_THRESHOLDS = (20, 10, 5)
LOW_STORAGE_PCT = 10.0

_last: dict[str, Any] = {"battery_fired": set(), "storage_fired": False, "offline_fired": False, "last": {}}


def battery_status() -> dict[str, Any]:
    """Battery percent and charging state via GetSystemPowerStatus (no deps)."""

    class POWERSTAT(ctypes.Structure):
        _fields_ = [
            ("ACLineStatus", ctypes.c_byte),
            ("BatteryFlag", ctypes.c_byte),
            ("BatteryLifePercent", ctypes.c_byte),
            ("Reserved1", ctypes.c_byte),
            ("BatteryLifeTime", ctypes.c_uint32),
            ("BatteryFullLifeTime", ctypes.c_uint32),
        ]

    ps = POWERSTAT()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(ps)):
        return {"ok": False, "error": "GetSystemPowerStatus failed"}
    pct = ps.BatteryLifePercent
    if pct > 100:
        pct = 100
    return {
        "ok": True,
        "percent": None if pct == 255 else pct,
        "charging": ps.ACLineStatus == 1,
        "on_battery": ps.ACLineStatus == 0,
    }


def storage_status() -> dict[str, Any]:
    try:
        total, used, free = shutil.disk_usage("C:\\")
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "free_gb": round(free / 2**30, 1), "total_gb": round(total / 2**30, 1), "free_pct": round(100 * free / total, 1)}


def online(timeout: float = 2.0) -> bool:
    try:
        socket.setdefaulttimeout(timeout)
        socket.create_connection(("1.1.1.1", 443)).close()
        return True
    except OSError:
        return False


def _publish(kind: str, message: str, **extra: Any) -> None:
    try:
        engine._publish(UI_SESSION, "system", {"kind": kind, "message": message, **extra})
    except Exception:
        pass


def notify(title: str, body: str) -> None:
    """Windows toast via the proven pc_notify path + task-event, thread-safe."""
    try:
        import asyncio

        import tools

        async def _go() -> None:
            await tools.execute("pc_notify", {"args": [title, body]})

        try:
            asyncio.get_running_loop()
            loop = asyncio.new_event_loop()
            try:
                loop.run_until_complete(_go())
            finally:
                loop.close()
        except RuntimeError:
            asyncio.run(_go())
    except Exception:
        pass
    _publish("system", body, title=title)


def _speak(line: str) -> None:
    """Speak naturally through the existing TTS pipeline (fire and forget)."""
    try:
        import asyncio
        import tts_stream

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            loop.create_task(tts_stream.speak_async(line))
        else:
            asyncio.run(tts_stream.speak_fast(line))
    except Exception:
        pass


_BATTERY_LINES = {
    20: "Sir, battery is at 20%. Please connect the charger so I can continue.",
    10: "Sir, battery is at 10% and dropping. Please connect the charger now.",
    5: "Sir, battery is critical at 5%. I am pausing tasks and saving progress.",
}


def check_once(speak: bool = True) -> dict[str, Any]:
    """One monitor pass (also used by tests)."""
    status = battery_status()
    _last["last"] = status
    if status.get("ok") and status.get("on_battery"):
        pct = status.get("percent")
        if isinstance(pct, int):
            for th in BATTERY_THRESHOLDS:
                if pct <= th and th not in _last["battery_fired"]:
                    _last["battery_fired"].add(th)
                    line = _BATTERY_LINES[th]
                    notify("Kyara", line)
                    _publish("battery", line, percent=pct, level="urgent" if th <= 10 else "info")
                    if speak:
                        _speak(line)
                    if th <= 5:
                        try:
                            from task_engine import engine as eng

                            for session in ("kyara-ui",):
                                try:
                                    eng.pause(session)
                                except Exception:
                                    pass
                        except Exception:
                            pass
    elif status.get("charging"):
        _last["battery_fired"].clear()

    st = storage_status()
    if st.get("ok") and not _last["storage_fired"] and st["free_pct"] < LOW_STORAGE_PCT:
        _last["storage_fired"] = True
        line = f"Sir, C: drive is low on storage — only {st['free_gb']} GB free."
        notify("Kyara", line)
        _publish("storage", line, **st)

    if not online():
        if not _last["offline_fired"]:
            _last["offline_fired"] = True
            notify("Kyara", "Sir, the internet connection seems to be down.")
            _publish("internet", "internet appears to be down")
    else:
        _last["offline_fired"] = False

    return {"battery": status, "storage": st, "online": online()}


def start(interval: float = CHECK_INTERVAL) -> None:
    """Start the monitor daemon (idempotent)."""
    import threading

    for t in threading.enumerate():
        if t.name == "kyara-sysmon" and t.is_alive():
            return

    def loop() -> None:
        time.sleep(10.0)  # let the app finish booting
        while True:
            try:
                check_once()
            except Exception:
                pass
            time.sleep(interval)

    threading.Thread(target=loop, name="kyara-sysmon", daemon=True).start()
