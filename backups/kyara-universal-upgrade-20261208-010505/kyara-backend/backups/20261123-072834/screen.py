"""Combined screen understanding: UIA geometry, optional OCR, window and screen.

Every field states how it was obtained. Nothing is inferred from pixels unless
OCR actually ran, and low-confidence OCR is never presented as certain.
"""

from __future__ import annotations

import asyncio
import ctypes
from typing import Any

import ocr
import uia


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
    controls: list[dict[str, Any]], words: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], int]:
    """Drop OCR words that land inside a UIA control already reported."""
    kept: list[dict[str, Any]] = []
    duplicates = 0
    for word in words:
        rect = word.get("rect") or {}
        cx, cy = rect.get("center_x"), rect.get("center_y")
        if cx is None or cy is None:
            kept.append(word)
            continue
        inside = False
        for control in controls:
            box = control.get("rect")
            if not box:
                continue
            if box["left"] <= cx <= box["right"] and box["top"] <= cy <= box["bottom"]:
                inside = True
                break
        if inside:
            duplicates += 1
            continue
        kept.append(word)
    return kept, duplicates


async def understand(
    title: str,
    depth: int = 3,
    limit: int = 60,
    with_ocr: bool = False,
    timeout: float = uia.DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Describe a window using UIA, and OCR only when explicitly requested."""
    screen = _screen_size()
    rect = await asyncio.to_thread(_window_rect, title, timeout)
    if rect is None:
        return {
            "ok": False,
            "message": f"no window matching {title!r}",
            "window": title,
            "screen": screen,
            "uia": [],
            "ocr": [],
            "capabilities": {"uia": True, "ocr": ocr.status()["available"]},
        }

    inspected = await uia.inspect(title, depth=depth, limit=limit, timeout=timeout)
    controls = [c for c in (inspected.get("controls") or []) if isinstance(c, dict)]
    located = [c for c in controls if c.get("rect")]
    unlocated = [c for c in controls if not c.get("rect")]

    ocr_words: list[dict[str, Any]] = []
    ocr_state = ocr.status()
    ocr_note = ""
    duplicates = 0
    if with_ocr:
        if not ocr_state["available"]:
            ocr_note = ocr_state["hint"]
        else:
            shot = await asyncio.to_thread(_capture_window, title)
            if not shot.get("ok"):
                ocr_note = str(shot.get("error") or "window capture failed")
            else:
                result = await asyncio.to_thread(
                    ocr.read_image,
                    str(shot["path"]),
                    40.0,
                    (int(shot.get("offset_x") or 0), int(shot.get("offset_y") or 0)),
                )
                if result.get("ok"):
                    ocr_words, duplicates = _dedupe(located, result.get("words") or [])
                else:
                    ocr_note = str(result.get("error") or "ocr failed")

    return {
        "ok": True,
        "message": f"{len(located)} located controls, {len(ocr_words)} ocr words",
        "window": title,
        "window_rect": rect,
        "screen": screen,
        "uia": located,
        "uia_without_geometry": [c.get("name") for c in unlocated][:20],
        "ocr": ocr_words,
        "ocr_duplicates_removed": duplicates,
        "ocr_note": ocr_note,
        "capabilities": {
            "uia": True,
            "ocr": ocr_state["available"],
            "ocr_hint": ocr_state["hint"],
        },
    }


def _capture_window(title: str) -> dict[str, Any]:
    """Capture one window through the existing pc-control screenshot verb."""
    import json
    import os
    import subprocess
    import sys
    import tempfile
    from pathlib import Path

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
