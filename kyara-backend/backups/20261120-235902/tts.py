from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

from config import settings


def available() -> bool:
    return settings.pc_skill.is_file()


def _parse(stdout: str) -> dict[str, Any] | None:
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


async def speak(text: str, voice: str | None = None, rate: int | None = None) -> dict[str, Any]:
    if settings.tts_engine.strip().lower() == "pocket":
        import tts_pocket

        return await tts_pocket.speak(text, voice=voice)
    if not available():
        return {"ok": False, "route": "none", "detail": f"pc-control skill not found at {settings.pc_skill}"}
    args = [sys.executable, str(settings.pc_skill), "say", text, "--json"]
    if voice:
        args.extend(["--voice", voice])
    if rate:
        args.extend(["--rate", str(rate)])
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            cwd=str(settings.pc_skill.parent),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=60)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return {"ok": False, "route": "skill", "detail": "speak timed out after 60s"}
    except OSError as exc:
        return {"ok": False, "route": "skill", "detail": f"{type(exc).__name__}: {exc}"}
    out = stdout.decode("utf-8", errors="replace")
    err = stderr.decode("utf-8", errors="replace")
    parsed = _parse(out)
    if proc.returncode != 0:
        detail = (err.strip() or out.strip() or f"exit code {proc.returncode}")[-2000:]
        return {"ok": False, "route": "skill", "detail": detail}
    if parsed is not None:
        ok = bool(parsed.get("ok", True))
        detail = str(parsed.get("detail") or parsed.get("error") or "")
        return {"ok": ok, "route": "skill", "detail": detail}
    return {"ok": True, "route": "skill", "detail": out.strip()[-2000:]}


async def speak_async(text: str, voice: str | None = None, rate: int | None = None) -> None:
    try:
        result = await speak(text, voice=voice, rate=rate)
        if not result["ok"]:
            print(f"tts failed: {result['detail']}", file=sys.stderr, flush=True)
    except Exception as exc:
        print(f"tts error: {exc!r}", file=sys.stderr, flush=True)
