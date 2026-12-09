"""Combined screen understanding: UIA geometry, optional OCR, window and screen.

Every field states how it was obtained. Nothing is inferred from pixels unless
OCR actually ran, and low-confidence OCR is never presented as certain.

UIA traversal is crash-prone in-process (native exit code 5 with no traceback),
so it never runs in the backend. ``understand`` spawns ``uia_run.py`` and reads
a structured result back; ``understand_local`` is the worker-side body.
"""

from __future__ import annotations

import asyncio
import ctypes
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import ocr
import uia

MAX_CONTROLS = 200
MAX_WORDS = 150
WORKER_TIMEOUT = 90.0
WORKER_SCRIPT = str(Path(__file__).with_name("uia_run.py"))


def _screen_size() -> dict[str, int]:
    try:
        user32 = ctypes.windll.user32
        return {
            "width": int(user32.GetSystemMetrics(0)),
            "height": int(user32.GetSystemMetrics(1)),
        }
    except Exception:
        return {"width": 0, "height": 0}


def _window_rect(title: str, timeout: float) -> dict[str, Any] | None:
    window = uia._find_window_sync(title, timeout)
    if window is None:
        return None
    return uia._rect_of(window)


def _dedupe(
    controls: list[dict[str, Any]],
    words: list[dict[str, Any]],
    window_rect: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Drop OCR words that land inside a UIA control already reported.

    Container controls (a Pane or Document spanning most of the window) are
    ignored: every word sits inside them, so treating them as owners would
    discard the whole OCR result.
    """
    window_area = 0
    if window_rect:
        window_area = max(0, int(window_rect.get("right", 0)) - int(window_rect.get("left", 0))) * max(
            0, int(window_rect.get("bottom", 0)) - int(window_rect.get("top", 0))
        )
    if not window_area and window_rect:
        window_area = int(window_rect.get("width") or 0) * int(window_rect.get("height") or 0)

    owners: list[dict[str, Any]] = []
    for control in controls:
        box = control.get("rect")
        if not box:
            continue
        area = max(0, int(box.get("right", 0)) - int(box.get("left", 0))) * max(
            0, int(box.get("bottom", 0)) - int(box.get("top", 0))
        )
        if window_area and area >= window_area * 0.6:
            continue
        owners.append(box)

    kept: list[dict[str, Any]] = []
    duplicates = 0
    for word in words:
        rect = word.get("rect") or {}
        cx, cy = rect.get("center_x"), rect.get("center_y")
        if cx is None or cy is None:
            kept.append(word)
            continue
        inside = False
        for box in owners:
            if box["left"] <= cx <= box["right"] and box["top"] <= cy <= box["bottom"]:
                inside = True
                break
        if inside:
            duplicates += 1
            continue
        kept.append(word)
    return kept, duplicates


def understand_local(
    title: str,
    depth: int = 3,
    limit: int = 60,
    with_ocr: bool = False,
    timeout: float = uia.DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Worker-side body. Runs in ``uia_run.py``, never in the backend."""
    if not title:
        try:
            from adapters import desktop

            title = str(desktop._active_sync().get("title") or "")
        except Exception:
            title = ""
    screen = _screen_size()
    ocr_state = ocr.status()
    capabilities = {
        "uia": True,
        "ocr": ocr_state["available"],
        "ocr_hint": ocr_state["hint"],
    }

    rect = _window_rect(title, timeout)
    if rect is None:
        return {
            "ok": False,
            "status": "no_window",
            "message": f"no window matching {title!r}",
            "window": title,
            "screen": screen,
            "uia": [],
            "ocr": [],
            "capabilities": capabilities,
        }

    uia_error = ""
    located: list[dict[str, Any]] = []
    unlocated: list[dict[str, Any]] = []
    try:
        inspected = asyncio.run(uia.inspect(title, depth=depth, limit=limit, timeout=timeout))
        if not inspected.get("ok"):
            uia_error = str(inspected.get("message") or "uia inspect failed")
        controls = [c for c in (inspected.get("controls") or []) if isinstance(c, dict)]
        located = [c for c in controls if c.get("rect")][:MAX_CONTROLS]
        unlocated = [c for c in controls if not c.get("rect")]
    except Exception as exc:
        uia_error = f"{type(exc).__name__}: {exc}"

    ocr_words: list[dict[str, Any]] = []
    ocr_note = ""
    duplicates = 0
    if with_ocr:
        if not ocr_state["available"]:
            ocr_note = ocr_state["hint"]
        else:
            shot = _capture_window(title)
            if not shot.get("ok"):
                ocr_note = str(shot.get("error") or "window capture failed")
            else:
                result = ocr.read_image(
                    str(shot["path"]),
                    40.0,
                    (int(shot.get("offset_x") or 0), int(shot.get("offset_y") or 0)),
                )
                if result.get("ok"):
                    ocr_words, duplicates = _dedupe(located, result.get("words") or [], rect)
                    ocr_words = ocr_words[:MAX_WORDS]
                else:
                    ocr_note = str(result.get("error") or "ocr failed")

    if uia_error and not ocr_words:
        status = "failed"
    elif uia_error:
        status = "partial"
    else:
        status = "completed"

    message = f"{len(located)} located controls, {len(ocr_words)} ocr words"
    if uia_error:
        message = f"uia unavailable ({uia_error}); {len(ocr_words)} ocr words"

    return {
        "ok": status != "failed",
        "status": status,
        "message": message,
        "window": title,
        "window_rect": rect,
        "screen": screen,
        "uia": located,
        "uia_without_geometry": [c.get("name") for c in unlocated][:20],
        "uia_error": uia_error,
        "ocr": ocr_words,
        "ocr_duplicates_removed": duplicates,
        "ocr_note": ocr_note,
        "capabilities": capabilities,
    }


def _worker_payload(
    title: str, depth: int, limit: int, with_ocr: bool, timeout: float
) -> dict[str, Any]:
    return {
        "action": "screen_understand",
        "title": title,
        "depth": depth,
        "limit": limit,
        "ocr": with_ocr,
        "timeout": timeout,
    }


def _run_worker(payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    """Run one screen-understanding pass in an isolated child process."""
    script = WORKER_SCRIPT
    try:
        proc = subprocess.run(
            [sys.executable, script, json.dumps(payload)],
            capture_output=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "status": "timeout",
            "message": f"screen understanding timed out after {timeout}s",
        }
    except OSError as exc:
        return {"ok": False, "status": "worker_error", "message": f"could not start worker: {exc}"}

    for line in reversed(proc.stdout.decode("utf-8", "replace").splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed

    detail = proc.stderr.decode("utf-8", "replace").strip()[-200:]
    return {
        "ok": False,
        "status": "worker_crashed",
        "message": f"uia worker exited {proc.returncode}: {detail or 'no output'}",
        "exit_code": proc.returncode,
    }


async def understand(
    title: str,
    depth: int = 3,
    limit: int = 60,
    with_ocr: bool = False,
    timeout: float = uia.DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Describe a window using UIA, and OCR only when explicitly requested."""
    payload = _worker_payload(title, depth, limit, with_ocr, timeout)
    result = await asyncio.to_thread(_run_worker, payload, WORKER_TIMEOUT)
    if not isinstance(result, dict):
        return {"ok": False, "status": "worker_error", "message": "worker returned no result"}
    result.setdefault("capabilities", {"uia": True, "ocr": ocr.status()["available"]})
    return result


def _capture_window(title: str) -> dict[str, Any]:
    """Capture one window through the existing pc-control screenshot verb."""
    import os
    import tempfile

    script = (
        Path(__file__).resolve().parent
        / ".opencode"
        / "skills"
        / "pc-control"
        / "scripts"
        / "pc.py"
    )
    if not script.is_file():
        return {"ok": False, "error": f"pc-control script missing at {script}"}
    target = Path(tempfile.gettempdir()) / "kyara-window-shot.png"
    try:
        completed = subprocess.run(
            [sys.executable, str(script), "screenshot", str(target), f"--window={title}", "--json"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except Exception as exc:
        return {"ok": False, "error": f"capture failed: {type(exc).__name__}: {exc}"}
    try:
        payload = json.loads(completed.stdout or "{}")
    except Exception:
        return {"ok": False, "error": "capture returned unreadable output"}
    if not payload.get("ok"):
        return {"ok": False, "error": str(payload.get("error") or payload.get("message") or "capture failed")}
    payload["path"] = str(target)
    return payload
