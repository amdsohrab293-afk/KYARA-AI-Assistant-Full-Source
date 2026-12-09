from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

from config import settings
import procreg

CREATE_NO_WINDOW = 0x08000000
NPM_BIN = Path.home() / "AppData" / "Roaming" / "npm"
OPENCODE_EXE = NPM_BIN / "node_modules" / "@opencode" / "cli" / "bin" / "opencode.exe"
SHELL_SUFFIXES = {".cmd", ".bat"}
MODEL_ERRORS = (
    "provider.no-route",
    "model unavailable",
    "no route",
    "model not found",
    "provider.free-limit",
    "free usage limit",
    "freeusagelimiterror",
    "credit_balance_exhausted",
    "insufficient_quota",
)
FALLBACK_REPLY = (
    "Kyara could not reach the language model just now. "
    "The failure was logged and recovery was attempted automatically. Please try again."
)
QUOTA_REPLY = (
    "Kyara's free model quota is exhausted right now, so no model could answer. "
    "The limit resets automatically; try again later, or connect a provider to OpenCode."
)


def _log(event: str, **fields: Any) -> None:
    record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, **fields}
    line = json.dumps(record, ensure_ascii=False, default=str)
    try:
        settings.log_path.parent.mkdir(parents=True, exist_ok=True)
        with settings.log_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass
    print(f"[opencode] {line}", flush=True)


def _is_model_error(text: str) -> bool:
    lowered = (text or "").lower()
    return any(marker in lowered for marker in MODEL_ERRORS)


def _is_quota_error(text: str | None) -> bool:
    lowered = (text or "").lower()
    markers = (
        "free usage limit",
        "free-limit",
        "freeusagelimiterror",
        "credit_balance_exhausted",
        "no credits remaining",
        "insufficient_quota",
        "quota exceeded",
    )
    return any(marker in lowered for marker in markers)


def _candidate_models(preferred: str | None) -> list[str]:
    ordered: list[str] = []
    for item in [preferred or settings.model, *settings.fallback_models]:
        if item and item not in ordered:
            ordered.append(item)
    return ordered


_SESSION_LOCKS: dict[str, asyncio.Lock] = {}
_LOCKS_GUARD = asyncio.Lock()
_PROCESS_SLOTS = asyncio.Semaphore(max(1, settings.max_concurrency))


async def _session_lock(session_id: str | None) -> asyncio.Lock | None:
    """One lock per session id.

    opencode writes every part of a turn into the session it was given. Two
    processes pointed at the same session interleave their parts, so a caller
    can receive another caller's text (observed as 'OK\\nOK'). Serialising per
    session keeps turns intact while still allowing different sessions to run
    in parallel.
    """
    if not session_id:
        return None
    async with _LOCKS_GUARD:
        lock = _SESSION_LOCKS.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            _SESSION_LOCKS[session_id] = lock
        return lock


def _release_session_lock(session_id: str | None) -> None:
    if not session_id:
        return
    lock = _SESSION_LOCKS.get(session_id)
    if lock is not None and not lock.locked() and not lock._waiters:
        _SESSION_LOCKS.pop(session_id, None)


def _sibling_exe(path: Path) -> Path | None:
    for name in ("opencode.exe", "opencode2.exe"):
        candidate = path.parent / name
        if candidate.is_file():
            return candidate
    return None


def _resolve() -> tuple[str, list[str]]:
    candidate = settings.opencode_bin
    path = Path(candidate)
    if path.is_file():
        suffix = path.suffix.lower()
        if suffix == ".exe":
            return str(path), []
        exe = _sibling_exe(path)
        if exe is not None:
            return str(exe), []
        if OPENCODE_EXE.is_file():
            return str(OPENCODE_EXE), []
        if suffix in SHELL_SUFFIXES:
            return "cmd.exe", ["/c", str(path)]
    found = shutil.which(candidate)
    if found:
        found_path = Path(found)
        if found_path.suffix.lower() == ".exe":
            return str(found_path), []
        exe = _sibling_exe(found_path)
        if exe is not None:
            return str(exe), []
        if OPENCODE_EXE.is_file():
            return str(OPENCODE_EXE), []
        if found_path.suffix.lower() in SHELL_SUFFIXES:
            return "cmd.exe", ["/c", str(found_path)]
    if OPENCODE_EXE.is_file():
        return str(OPENCODE_EXE), []
    return candidate, []


def _executable() -> str:
    return _resolve()[0]


def _spawn_flags() -> int:
    return CREATE_NO_WINDOW if os.name == "nt" else 0


def _argv(opencode_args: Sequence[str]) -> list[str]:
    exe, prefix = _resolve()
    return [exe, *prefix, *opencode_args]


def _exit_hint(code: int) -> str:
    if code == 3221225794:
        return (
            "opencode exited with code 3221225794 (0xC0000142, STATUS_DLL_INIT_FAILED): "
            "the launcher could not start. This happens when the npm .cmd shim is run "
            "without a console. Set OPENCODE_BIN to the real executable at "
            f"{OPENCODE_EXE}"
        )
    return f"opencode exited with code {code}"


def build_args(
    message: str,
    session_id: str | None = None,
    model: str | None = None,
    agent: str | None = None,
    files: Sequence[str] | None = None,
) -> list[str]:
    args: list[str] = [settings.opencode_bin, "run", "--format", "json"]
    if settings.auto_approve:
        args.append("--auto")
    if settings.archived:
        args.append("--archived")
    args.extend(["--model", model or settings.model])
    args.extend(["--agent", agent or settings.agent])
    if session_id:
        args.extend(["-s", session_id])
    for path in files or []:
        args.extend(["-f", str(path)])
    args.append(message)
    return args


async def _drain(stream: asyncio.StreamReader | None) -> str:
    if stream is None:
        return ""
    chunks: list[bytes] = []
    while True:
        chunk = await stream.read(4096)
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks).decode("utf-8", errors="replace")


async def _stderr_text(task: asyncio.Task[str]) -> str:
    try:
        return await asyncio.wait_for(task, timeout=5)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        task.cancel()
        return ""


def _tool_status(part: dict[str, Any]) -> str:
    state = part.get("state")
    if isinstance(state, dict):
        status = state.get("status")
        if status:
            return str(status)
    return str(part.get("status") or "")


async def stream(
    message: str,
    session_id: str | None = None,
    model: str | None = None,
    agent: str | None = None,
    files: Sequence[str] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    args = build_args(message, session_id=session_id, model=model, agent=agent, files=files)
    argv = _argv(args[1:])
    await _PROCESS_SLOTS.acquire()
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(settings.workdir),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=1024 * 1024 * 16,
            creationflags=_spawn_flags(),
        )
    except FileNotFoundError:
        _PROCESS_SLOTS.release()
        _log("spawn_failed", reason="not_found", bin=settings.opencode_bin)
        yield {
            "type": "error",
            "message": f"opencode executable not found: {settings.opencode_bin}. Install it or set OPENCODE_BIN.",
        }
        yield {"type": "done", "reply": "", "session_id": session_id or ""}
        return
    except OSError as exc:
        _PROCESS_SLOTS.release()
        _log("spawn_failed", reason=type(exc).__name__, detail=str(exc))
        yield {"type": "error", "message": f"failed to start opencode: {exc}"}
        yield {"type": "done", "reply": "", "session_id": session_id or ""}
        return

    stderr_task = asyncio.create_task(_drain(proc.stderr))
    procreg.add(proc)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + settings.timeout
    parts: dict[str, str] = {}
    raw: list[str] = []
    session = session_id or ""
    announced = False
    timed_out = False
    reported = False

    try:
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                timed_out = True
                break
            if proc.stdout is None:
                break
            try:
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=remaining)
            except asyncio.TimeoutError:
                timed_out = True
                break
            if not line:
                break
            text = line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                event = json.loads(text)
            except json.JSONDecodeError:
                raw.append(text)
                continue
            if not isinstance(event, dict):
                raw.append(text)
                continue

            seen = event.get("sessionID") or ""
            if seen and not announced:
                session = str(seen)
                announced = True
                yield {"type": "session", "session_id": session}

            kind = event.get("type")
            part = event.get("part")
            part = part if isinstance(part, dict) else {}

            if kind == "text":
                pid = str(part.get("id") or "")
                full = str(part.get("text") or "")
                previous = parts.get(pid, "")
                delta = full[len(previous) :] if full.startswith(previous) else full
                parts[pid] = full
                if delta:
                    yield {"type": "delta", "text": delta}
            elif kind == "tool_use":
                yield {"type": "tool", "name": str(part.get("tool") or ""), "status": _tool_status(part)}
            elif kind == "step_finish":
                tokens = part.get("tokens")
                yield {
                    "type": "usage",
                    "cost": part.get("cost"),
                    "tokens": tokens if isinstance(tokens, dict) else {},
                }
            elif kind == "error":
                error = event.get("error")
                if isinstance(error, dict):
                    detail = error.get("message") or error.get("type")
                else:
                    detail = error
                reported = True
                yield {"type": "error", "message": str(detail or "unknown error")}
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        procreg.remove(proc)
        _PROCESS_SLOTS.release()

    stderr_text = await _stderr_text(stderr_task)

    if timed_out:
        _log("timeout", model=model or settings.model, seconds=settings.timeout)
        yield {"type": "error", "message": f"opencode timed out after {settings.timeout}s"}
    elif proc.returncode not in (0, None) and not parts and not reported:
        detail = stderr_text.strip() or "\n".join(raw).strip() or _exit_hint(proc.returncode)
        _log("exit_nonzero", code=proc.returncode, model=model or settings.model, detail=detail[:300])
        yield {"type": "error", "message": detail}

    reply = "\n".join(parts.values())
    if settings.max_chars > 0 and len(reply) > settings.max_chars:
        reply = reply[: settings.max_chars]
    yield {"type": "done", "reply": reply, "session_id": session}


async def _ask_attempts(
    message: str,
    session_id: str | None = None,
    model: str | None = None,
    agent: str | None = None,
    files: Sequence[str] | None = None,
) -> dict[str, Any]:
    candidates = _candidate_models(model)
    attempts = max(1, settings.retries + 1)
    last: dict[str, Any] = {"reply": "", "session_id": session_id or "", "error": None, "usage": {}}
    for index, candidate in enumerate(candidates):
        for attempt in range(1, attempts + 1):
            reply = ""
            session = session_id or ""
            error: str | None = None
            usage: dict[str, Any] = {}
            # A failed attempt can leave partial (possibly malformed) output in the
            # shared session; later attempts start a FRESH session so the next
            # model never receives the previous one's broken output.
            use_session = session_id if (index == 0 and attempt == 1) else None
            async for event in stream(
                message,
                session_id=use_session,
                model=candidate,
                agent=agent,
                files=files,
            ):
                kind = event.get("type")
                if kind == "delta":
                    reply += str(event.get("text") or "")
                elif kind == "session":
                    session = str(event.get("session_id") or session)
                elif kind == "usage":
                    usage = {"cost": event.get("cost"), "tokens": event.get("tokens") or {}}
                elif kind == "error":
                    error = str(event.get("message") or "unknown error")
                elif kind == "done":
                    reply = str(event.get("reply") or reply)
                    session = str(event.get("session_id") or session)
            last = {"reply": reply, "session_id": session, "error": error, "usage": usage}
            if reply and not error:
                from nvidia_router import reply_leak_category

                leak = reply_leak_category(reply)
                if leak:
                    _log(
                        "malformed_output",
                        model=candidate,
                        attempt=attempt,
                        category=leak,
                    )
                    last["error"] = f"malformed model output ({leak})"
                    if attempt < attempts:
                        await asyncio.sleep(min(2 ** (attempt - 1), 4))
                    continue
                if candidate != (model or settings.model) or attempt > 1:
                    _log(
                        "recovered",
                        model=candidate,
                        attempt=attempt,
                        previous_error=last.get("error"),
                    )
                return last
            if error and _is_model_error(error):
                _log("model_unavailable", model=candidate, attempt=attempt, error=error)
                break
            _log("attempt_failed", model=candidate, attempt=attempt, error=error)
            if attempt < attempts:
                await asyncio.sleep(min(2 ** (attempt - 1), 4))
        if index + 1 < len(candidates):
            _log("model_fallback", failed=candidate, next=candidates[index + 1])
    _log("exhausted", models=candidates, error=last.get("error"))
    if not last.get("reply"):
        last["reply"] = QUOTA_REPLY if _is_quota_error(last.get("error")) else FALLBACK_REPLY
    return last


async def ask(
    message: str,
    session_id: str | None = None,
    model: str | None = None,
    agent: str | None = None,
    files: Sequence[str] | None = None,
) -> dict[str, Any]:
    lock = await _session_lock(session_id)
    if lock is None:
        return await _ask_attempts(
            message, session_id=session_id, model=model, agent=agent, files=files
        )
    async with lock:
        try:
            return await _ask_attempts(
                message, session_id=session_id, model=model, agent=agent, files=files
            )
        finally:
            _release_session_lock(session_id)


async def _run(args: Sequence[str]) -> str:
    argv = _argv(args[1:])
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(settings.workdir),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=1024 * 1024 * 16,
            creationflags=_spawn_flags(),
        )
    except (FileNotFoundError, OSError):
        return ""
    procreg.add(proc)
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=settings.timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return ""
    finally:
        procreg.remove(proc)
    return stdout.decode("utf-8", errors="replace")


async def list_models() -> list[str]:
    output = await _run([settings.opencode_bin, "models"])
    return [line.strip() for line in output.splitlines() if line.strip()]


async def version() -> str:
    output = await _run([settings.opencode_bin, "--version"])
    return output.strip()
