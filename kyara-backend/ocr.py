"""Optional local OCR adapter.

Tesseract is resolved from an explicit path first, then PATH, so a working
install is used even when PATH is not configured for the service account.
When neither the binary nor pytesseract is present every call returns an
explicit ``available: False`` result instead of raising.

All processing is local. Image contents are never sent anywhere.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

INSTALL_HINT = (
    "OCR unavailable. Install the Tesseract binary (UB Mannheim build for Windows) "
    "and `pip install pytesseract` into the backend interpreter. No download was attempted."
)

KNOWN_BINARIES = (
    Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
    Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"),
)


def _binary() -> str:
    override = os.environ.get("KYARA_TESSERACT", "").strip()
    if override and Path(override).is_file():
        return override
    for candidate in KNOWN_BINARIES:
        if candidate.is_file():
            return str(candidate)
    return shutil.which("tesseract") or ""


def _version(binary: str) -> str:
    if not binary:
        return ""
    try:
        import pytesseract

        pytesseract.pytesseract.tesseract_cmd = binary
        return str(pytesseract.get_tesseract_version())
    except Exception:
        return ""


def status() -> dict[str, Any]:
    """Report OCR readiness without importing anything heavy."""
    binary = _binary()
    module = True
    try:
        import pytesseract  # noqa: F401
    except Exception:
        module = False
    available = bool(binary) and module
    return {
        "ok": available,
        "available": available,
        "binary": binary,
        "version": _version(binary) if available else "",
        "pytesseract": module,
        "hint": "" if available else INSTALL_HINT,
    }


def _clean(value: Any) -> int:
    try:
        return int(value)
    except Exception:
        return 0


def read_image(path: str, min_confidence: float = 40.0, offset: tuple[int, int] = (0, 0)) -> dict[str, Any]:
    """OCR an image file, returning text with screen-space boxes.

    ``offset`` shifts boxes back into screen coordinates when the image is a
    crop of a window, so callers never have to add the window origin twice.
    """
    ready = status()
    if not ready["available"]:
        return {
            "ok": False,
            "available": False,
            "error": "ocr_unavailable",
            "hint": ready["hint"],
            "text": "",
            "words": [],
        }
    target = Path(path)
    if not target.is_file():
        return {"ok": False, "available": True, "error": "image_missing", "text": "", "words": []}
    try:
        import pytesseract
        from PIL import Image

        pytesseract.pytesseract.tesseract_cmd = ready["binary"]
        image = Image.open(target)
        if image.width <= 0 or image.height <= 0:
            return {"ok": False, "available": True, "error": "image_empty", "text": "", "words": []}
        data = pytesseract.image_to_data(image, output_type=pytesseract.Output.DICT)
    except Exception as exc:
        return {
            "ok": False,
            "available": True,
            "error": f"ocr_failed: {type(exc).__name__}: {exc}",
            "text": "",
            "words": [],
        }
    dx, dy = offset
    words: list[dict[str, Any]] = []
    for index, raw in enumerate(data.get("text") or []):
        text = str(raw or "").strip()
        if not text:
            continue
        confidence = float(data["conf"][index] or 0)
        left = _clean(data["left"][index]) + dx
        top = _clean(data["top"][index]) + dy
        width = _clean(data["width"][index])
        height = _clean(data["height"][index])
        if width <= 0 or height <= 0:
            continue
        words.append(
            {
                "text": text[:80],
                "confidence": round(confidence, 1),
                "certain": confidence >= min_confidence,
                "rect": {
                    "left": left,
                    "top": top,
                    "right": left + width,
                    "bottom": top + height,
                    "width": width,
                    "height": height,
                    "center_x": left + width // 2,
                    "center_y": top + height // 2,
                },
            }
        )
    return {
        "ok": True,
        "available": True,
        "text": " ".join(w["text"] for w in words),
        "words": words,
        "certain_words": sum(1 for w in words if w["certain"]),
        "min_confidence": min_confidence,
    }
