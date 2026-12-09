"""Registry of live child processes belonging to the current task.

`/api/task/cancel` kills everything registered here so a cancelled task
cannot leave a UIA automation worker or an opencode call running.
"""

from __future__ import annotations

import subprocess
import threading
from typing import Any

_LOCK = threading.Lock()
_PROCS: set[Any] = set()


def add(proc: Any) -> None:
    with _LOCK:
        _PROCS.add(proc)


def remove(proc: Any) -> None:
    with _LOCK:
        _PROCS.discard(proc)


def kill_all() -> int:
    """Terminate+kill every registered child; returns how many were stopped."""
    with _LOCK:
        procs = list(_PROCS)
    killed = 0
    for proc in procs:
        try:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
            killed += 1
        except Exception:
            pass
    with _LOCK:
        _PROCS.clear()
    return killed
