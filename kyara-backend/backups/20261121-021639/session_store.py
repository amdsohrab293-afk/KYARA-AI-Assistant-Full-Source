from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from config import BASE_DIR

STORE_FILE = BASE_DIR / "sessions.json"


class SessionStore:
    def __init__(self, path: Path = STORE_FILE) -> None:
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
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self._path)

    async def get(self, key: str) -> dict[str, Any] | None:
        async with self._lock:
            entry = self._data.get(key)
            return dict(entry) if entry else None

    async def set(self, key: str, session_id: str, title: str | None = None) -> dict[str, Any]:
        async with self._lock:
            now = time.time()
            existing = self._data.get(key, {})
            entry = {
                "session_id": session_id,
                "created": existing.get("created", now),
                "updated": now,
                "title": title if title is not None else existing.get("title", ""),
            }
            self._data[key] = entry
            self._write()
            return dict(entry)

    async def reset(self, key: str) -> bool:
        async with self._lock:
            removed = self._data.pop(key, None)
            if removed is not None:
                self._write()
            return removed is not None

    async def all(self) -> dict[str, dict[str, Any]]:
        async with self._lock:
            return {k: dict(v) for k, v in self._data.items()}


store = SessionStore()
