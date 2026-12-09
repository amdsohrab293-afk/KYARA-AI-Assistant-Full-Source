from __future__ import annotations

import json
import time
from typing import Any

from config import settings

STAGES = (
    "request_received",
    "queued",
    "model_started",
    "first_token",
    "model_completed",
    "tool_selected",
    "tool_started",
    "tool_completed",
    "text_delivered",
    "tts_started",
    "first_audio",
    "playback_started",
    "delivery_completed",
)


class Trace:
    """Monotonic stage timer. Records timings only, never message contents."""

    __slots__ = ("name", "_t0", "_marks", "_meta")

    def __init__(self, name: str = "chat") -> None:
        self.name = name
        self._t0 = time.monotonic()
        self._marks: dict[str, float] = {}
        self._meta: dict[str, Any] = {}

    def mark(self, stage: str) -> float:
        now = time.monotonic()
        if stage not in self._marks:
            self._marks[stage] = now
        return round((now - self._t0) * 1000.0, 1)

    def since(self, stage: str) -> float | None:
        start = self._marks.get(stage)
        if start is None:
            return None
        return round((time.monotonic() - start) * 1000.0, 1)

    def meta(self, **fields: Any) -> None:
        self._meta.update(fields)

    def elapsed(self) -> float:
        return round((time.monotonic() - self._t0) * 1000.0, 1)

    def spans(self) -> dict[str, float]:
        ordered = [(s, self._marks[s]) for s in STAGES if s in self._marks]
        out: dict[str, float] = {}
        for index, (stage, at) in enumerate(ordered):
            end = ordered[index + 1][1] if index + 1 < len(ordered) else time.monotonic()
            out[stage] = round((end - at) * 1000.0, 1)
        return out

    def as_dict(self) -> dict[str, Any]:
        return {
            "trace": self.name,
            "total_ms": self.elapsed(),
            "marks_ms": {s: round((t - self._t0) * 1000.0, 1) for s, t in self._marks.items()},
            "spans_ms": self.spans(),
            **self._meta,
        }

    def emit(self) -> dict[str, Any]:
        payload = self.as_dict()
        try:
            settings.log_path.parent.mkdir(parents=True, exist_ok=True)
            with settings.log_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"event": "timing", **payload}, ensure_ascii=False) + "\n")
        except OSError:
            pass
        return payload


def now_ms() -> float:
    return round(time.monotonic() * 1000.0, 1)
