from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from config import BASE_DIR, settings

LOCK_FILE = BASE_DIR / "telegram.lock"

TG_TIMEOUT = 40.0
BACKEND_TIMEOUT = float(settings.timeout) + 60.0
TYPING_INTERVAL = 4.0
MAX_BACKOFF = 60.0


def api_url(method: str) -> str:
    if not settings.telegram_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set")
    return f"{settings.telegram_api}/bot{settings.telegram_token}/{method}"


def redact(text: str) -> str:
    token = settings.telegram_token
    if token and token in text:
        return text.replace(token, "<token>")
    return text


def session_key(chat_id: int) -> str:
    return f"tg:{chat_id}"


def allowed(chat_id: int) -> bool:
    if not settings.telegram_allowed:
        return True
    return chat_id in settings.telegram_allowed


def chunk(text: str, limit: int | None = None) -> list[str]:
    cap = limit or settings.telegram_chunk
    body = (text or "").strip()
    if not body:
        return ["(no reply)"]
    if len(body) <= cap:
        return [body]
    parts: list[str] = []
    remaining = body
    while len(remaining) > cap:
        window = remaining[:cap]
        cut = window.rfind("\n\n")
        if cut < cap // 2:
            cut = window.rfind("\n")
        if cut < cap // 2:
            cut = window.rfind(" ")
        if cut < cap // 2:
            cut = cap
        parts.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    if remaining:
        parts.append(remaining)
    return [p for p in parts if p]


def read_lock() -> int:
    try:
        return int(LOCK_FILE.read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError):
        return 0


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return code.value == 259
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def acquire_lock() -> int | None:
    holder = read_lock()
    if holder and holder != os.getpid() and _alive(holder):
        return None
    try:
        LOCK_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        return os.getpid()
    return os.getpid()


def release_lock() -> None:
    if read_lock() == os.getpid():
        try:
            LOCK_FILE.unlink()
        except OSError:
            pass


def ogg_opus(wav: bytes) -> bytes:
    import io
    import wave

    try:
        import av
        from av.audio.resampler import AudioResampler
    except Exception:
        return b""
    try:
        with wave.open(io.BytesIO(wav), "rb") as handle:
            rate = handle.getframerate()
            frames = handle.readframes(handle.getnframes())
    except (wave.Error, EOFError):
        return b""
    import numpy as np

    samples = np.frombuffer(frames, dtype="<i2").astype("float32") / 32768.0
    if samples.size == 0:
        return b""
    buffer = io.BytesIO()
    try:
        container = av.open(buffer, "w", format="ogg")
        stream = container.add_stream("libopus", rate=48000)
        stream.layout = "mono"
        resampler = AudioResampler(format="s16", layout="mono", rate=48000)
        frame = av.AudioFrame.from_ndarray(samples.reshape(1, -1), format="flt", layout="mono")
        frame.sample_rate = rate
        for resampled in resampler.resample(frame):
            for packet in stream.encode(resampled):
                container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
        container.close()
    except Exception:
        return b""
    return buffer.getvalue()


class Telegram:
    def __init__(self) -> None:
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(TG_TIMEOUT, read=TG_TIMEOUT + 10))
        self.backend = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=5.0, read=BACKEND_TIMEOUT, write=30.0, pool=5.0)
        )
        self.locks: dict[int, asyncio.Lock] = {}
        self._voice_tasks: set[asyncio.Task[Any]] = set()

    async def aclose(self) -> None:
        await self.client.aclose()
        await self.backend.aclose()

    async def call(self, method: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        response = await self.client.post(api_url(method), json=payload or {})
        try:
            data = response.json()
        except json.JSONDecodeError:
            raise RuntimeError(f"telegram {method} returned non-json {response.status_code}")
        if not data.get("ok"):
            description = str(data.get("description") or "unknown error")
            raise RuntimeError(f"telegram {method} failed: {redact(description)}")
        return data.get("result")

    async def send(self, chat_id: int, text: str) -> None:
        for part in chunk(text):
            await self.call(
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": part,
                    "disable_web_page_preview": True,
                },
            )

    async def send_voice(self, chat_id: int, ogg: bytes) -> dict[str, Any]:
        response = await self.client.post(
            api_url("sendVoice"),
            data={"chat_id": str(chat_id)},
            files={"voice": ("kyara.ogg", ogg, "audio/ogg")},
        )
        try:
            data = response.json()
        except json.JSONDecodeError:
            raise RuntimeError(f"telegram sendVoice returned non-json {response.status_code}")
        if not data.get("ok"):
            raise RuntimeError(f"telegram sendVoice failed: {redact(str(data.get('description') or 'unknown'))}")
        return data.get("result") or {}

    async def typing(self, chat_id: int, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.call("sendChatAction", {"chat_id": chat_id, "action": "typing"})
            except Exception:
                pass
            try:
                await asyncio.wait_for(stop.wait(), timeout=TYPING_INTERVAL)
            except asyncio.TimeoutError:
                continue

    async def ask(self, chat_id: int, text: str, new: bool = False) -> str:
        payload: dict[str, Any] = {
            "message": text,
            "session": session_key(chat_id),
            "speak": settings.telegram_speak,
        }
        if new:
            payload["new"] = True
        try:
            response = await self.backend.post(f"{settings.backend_url}/api/chat", json=payload)
        except httpx.ConnectError:
            return f"Kyara backend is not running at {settings.backend_url}."
        except httpx.TimeoutException:
            return "Kyara took too long to answer."
        if response.status_code != 200:
            return f"Kyara backend returned HTTP {response.status_code}."
        try:
            data = response.json()
        except json.JSONDecodeError:
            return "Kyara backend returned an unreadable response."
        reply = str(data.get("reply") or "").strip()
        error = str(data.get("error") or "").strip()
        if error and not reply:
            return f"Kyara could not answer: {error[:400]}"
        if error and reply:
            return f"{reply}\n\n(note: {error[:200]})"
        return reply or "(no reply)"

    async def reset(self, chat_id: int) -> bool:
        try:
            response = await self.backend.post(
                f"{settings.backend_url}/api/sessions/reset",
                json={"session": session_key(chat_id)},
            )
            return response.status_code == 200
        except httpx.HTTPError:
            return False

    async def status(self, chat_id: int) -> str:
        try:
            health = (await self.backend.get(f"{settings.backend_url}/health")).json()
        except httpx.HTTPError:
            return f"Backend unreachable at {settings.backend_url}."
        try:
            sessions = (await self.backend.get(f"{settings.backend_url}/api/sessions")).json()
        except httpx.HTTPError:
            sessions = {}
        entry = sessions.get(session_key(chat_id)) if isinstance(sessions, dict) else None
        session_id = (entry or {}).get("session_id") or "none"
        return (
            f"opencode: {health.get('opencode') or 'unknown'}\n"
            f"model: {health.get('model')}\n"
            f"agent: {health.get('agent')}\n"
            f"session: {session_id}"
        )

    async def speak(self, chat_id: int, text: str) -> None:
        try:
            response = await self.backend.post(
                f"{settings.backend_url}/api/tts/audio",
                json={"text": text[:600]},
            )
            if response.status_code != 200:
                print(f"tts audio failed: {response.status_code}", file=sys.stderr)
                return
            ogg = await asyncio.to_thread(ogg_opus, response.content)
            if not ogg:
                print("tts audio could not be encoded to ogg", file=sys.stderr)
                return
            await self.send_voice(chat_id, ogg)
        except Exception as exc:
            print(f"voice delivery failed: {type(exc).__name__}: {redact(str(exc))}", file=sys.stderr)

    async def handle(self, update: dict[str, Any]) -> None:
        message = update.get("message")
        if not isinstance(message, dict):
            return
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        if not isinstance(chat_id, int):
            return
        text = message.get("text")
        if not isinstance(text, str) or not text.strip():
            await self.send(chat_id, "I can only read text messages for now.")
            return
        if not allowed(chat_id):
            print(f"denied chat_id={chat_id} user={(message.get('from') or {}).get('id')}", file=sys.stderr)
            return
        command = text.strip().split()[0].lower().split("@")[0]
        if command in {"/start", "/help"}:
            await self.send(
                chat_id,
                "Kyara is online. Send me anything and I will answer.\n"
                "/new - start a fresh conversation\n"
                "/status - backend and session info\n"
                "/id - show this chat id",
            )
            return
        if command == "/id":
            await self.send(chat_id, f"chat id: {chat_id}")
            return
        if command in {"/new", "/reset"}:
            ok = await self.reset(chat_id)
            await self.send(chat_id, "Started a fresh conversation." if ok else "Could not reset the session.")
            return
        if command == "/status":
            await self.send(chat_id, await self.status(chat_id))
            return
        lock = self.locks.setdefault(chat_id, asyncio.Lock())
        if lock.locked():
            await self.send(chat_id, "Still working on your previous message.")
            return
        async with lock:
            stop = asyncio.Event()
            typing = asyncio.create_task(self.typing(chat_id, stop))
            try:
                reply = await self.ask(chat_id, text)
            finally:
                stop.set()
                typing.cancel()
                try:
                    await typing
                except (asyncio.CancelledError, Exception):
                    pass
            await self.send(chat_id, reply)
            if settings.telegram_speak and reply and not reply.startswith("Kyara could not answer"):
                task = asyncio.create_task(self.speak(chat_id, reply))
                self._voice_tasks.add(task)
                task.add_done_callback(self._voice_tasks.discard)

    async def poll_once(self, offset: int, timeout: int) -> tuple[list[dict[str, Any]], int]:
        result = await self.call(
            "getUpdates",
            {
                "offset": offset,
                "timeout": timeout,
                "allowed_updates": ["message"],
            },
        )
        updates = result if isinstance(result, list) else []
        for update in updates:
            update_id = update.get("update_id")
            if isinstance(update_id, int):
                offset = max(offset, update_id + 1)
        return updates, offset

    async def run(self, once: bool = False, discover: bool = False) -> int:
        me = await self.call("getMe")
        username = (me or {}).get("username") or "unknown"
        print(f"connected as @{username}", flush=True)
        if discover:
            updates, _ = await self.poll_once(0, 0)
            if not updates:
                print("no pending updates; send the bot a message first", flush=True)
                return 1
            for update in updates:
                message = update.get("message") or {}
                chat = message.get("chat") or {}
                sender = message.get("from") or {}
                print(
                    f"chat_id={chat.get('id')} type={chat.get('type')} "
                    f"user_id={sender.get('id')} username={sender.get('username')} "
                    f"text={(message.get('text') or '')[:60]!r}",
                    flush=True,
                )
            return 0
        offset = 0
        backoff = 1.0
        while True:
            try:
                updates, offset = await self.poll_once(offset, settings.telegram_poll)
                backoff = 1.0
                for update in updates:
                    try:
                        await self.handle(update)
                    except Exception as exc:
                        print(f"handler error: {type(exc).__name__}: {redact(str(exc))}", file=sys.stderr)
                if once:
                    return 0
            except RuntimeError as exc:
                message = redact(str(exc))
                if "409" in message or "Conflict" in message:
                    print("another poller is already running for this token", file=sys.stderr)
                else:
                    print(f"poll error: {message}", file=sys.stderr)
                if once:
                    return 1
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, MAX_BACKOFF)
            except (httpx.HTTPError, OSError) as exc:
                print(f"network error: {type(exc).__name__}", file=sys.stderr)
                if once:
                    return 1
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, MAX_BACKOFF)


async def main_async(args: argparse.Namespace) -> int:
    if not settings.telegram_token:
        print("TELEGRAM_BOT_TOKEN is not set in .env", file=sys.stderr)
        return 2
    if not settings.telegram_enabled:
        print("KYARA_TELEGRAM_ENABLED is false", file=sys.stderr)
        return 2
    bot = Telegram()
    try:
        if args.check:
            me = await bot.call("getMe")
            print(json.dumps({"ok": True, "username": (me or {}).get("username")}, indent=2))
            return 0
        if args.discover:
            return await bot.run(discover=True)
        holder = acquire_lock()
        if holder is None:
            print(
                f"another kyara telegram bot is already running (pid {read_lock()}); "
                "stop it first or pass --force-lock",
                file=sys.stderr,
            )
            return 3
        try:
            return await bot.run(once=args.once)
        finally:
            release_lock()
    finally:
        await bot.aclose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Kyara Telegram bridge")
    parser.add_argument("--check", action="store_true", help="validate the token and exit")
    parser.add_argument("--once", action="store_true", help="process one batch of updates and exit")
    parser.add_argument("--discover", action="store_true", help="print pending chat ids and exit")
    parser.add_argument("--force-lock", action="store_true", help="take over a stale lock file")
    args = parser.parse_args()
    if args.force_lock:
        try:
            LOCK_FILE.unlink()
        except OSError:
            pass
    try:
        return asyncio.run(main_async(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
