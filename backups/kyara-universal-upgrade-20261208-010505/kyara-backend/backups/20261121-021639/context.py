from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from config import BASE_DIR

CONTEXT_FILE = BASE_DIR / "context.json"
MAX_KEYS = 200


class ContextStore:
    """Per-session working memory: active app, tab, song, contact, draft, scroll."""

    def __init__(self, path=CONTEXT_FILE) -> None:
        self._path = path
        self._lock = asyncio.Lock()
        self._data: dict[str, dict[str, Any]] = self._read()

    def _read(self) -> dict[str, dict[str, Any]]:
        if not self._path.is_file():
            return {}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return {str(k): v for k, v in raw.items() if isinstance(v, dict)}

    def _write(self) -> None:
        try:
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._data, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._path)
        except OSError:
            pass

    async def get(self, key: str) -> dict[str, Any]:
        async with self._lock:
            return dict(self._data.get(key, {}))

    async def update(self, key: str, **fields: Any) -> dict[str, Any]:
        async with self._lock:
            entry = dict(self._data.get(key, {}))
            for name, value in fields.items():
                if value is None:
                    continue
                entry[name] = value
            entry["updated"] = time.time()
            self._data[key] = entry
            if len(self._data) > MAX_KEYS:
                oldest = sorted(self._data, key=lambda k: self._data[k].get("updated", 0))
                for stale in oldest[: len(self._data) - MAX_KEYS]:
                    self._data.pop(stale, None)
            self._write()
            return dict(entry)

    async def clear(self, key: str) -> None:
        async with self._lock:
            if self._data.pop(key, None) is not None:
                self._write()


store = ContextStore()
