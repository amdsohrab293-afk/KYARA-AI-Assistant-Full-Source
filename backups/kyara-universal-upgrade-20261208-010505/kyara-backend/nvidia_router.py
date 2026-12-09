from __future__ import annotations

import asyncio
import json
import re
import time
from collections import deque
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx

from config import settings

FAILOVER_STATUS = {408, 429, 500, 502, 503, 504}
AUTH_STATUS = {401, 403}
BAD_REQUEST_STATUS = {400, 404, 422}
BILLING_STATUS = {402}
SILENT_REPLY = (
    "Kyara is briefly busy reaching a model. The request was queued and retried "
    "automatically. Please try again in a moment."
)

HEALTHY = "HEALTHY"
DEGRADED = "DEGRADED"
OPEN = "OPEN"
HALF_OPEN = "HALF_OPEN"
RECOVERED = "RECOVERED"

TOOL_SUPPORT: dict[str, str] = {
    "nvidia/nemotron-3-ultra-550b-a55b": "native",
    "minimaxai/minimax-m3.1-flash": "native",
    "z-ai/glm-5.3-flash": "unknown",
    "moonshotai/kimi-k3.1-pro": "unknown",
}

REGISTRY_PATH = Path(__file__).resolve().parent / "data" / "models.json"


def load_registry(path: Path | None = None) -> list[dict[str, Any]]:
    """Model slots from the shared registry, ordered by priority.

    The registry holds model ids and KEY REFERENCES only — never secret values.
    Returns an empty list when the file is missing or malformed so the caller
    can fall back to the legacy positional configuration.
    """
    target = path or REGISTRY_PATH
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    models = raw.get("models") if isinstance(raw, dict) else None
    if not isinstance(models, list):
        return []
    entries = [
        m
        for m in models
        if isinstance(m, dict)
        and m.get("enabled", True)
        and str(m.get("provider") or "") == "nvidia"
        and str(m.get("tier") or "specialist") == "specialist"
    ]
    entries.sort(key=lambda m: (int(m.get("priority") or 0), int(m.get("slot") or 0)))
    return entries


def _log(event: str, **fields: Any) -> None:
    record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, "router": "nvidia", **fields}
    line = json.dumps(record, ensure_ascii=False, default=str)
    try:
        settings.log_path.parent.mkdir(parents=True, exist_ok=True)
        with settings.log_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass
    print(f"[nvidia] {line}", flush=True)


# Raw provider syntax and special-token garbage that must never reach the user.
# Catches e.g. "]<]minimax[>[<tool_call>" and "<|im_start|>" style leakage.
_TC = "tool_call"
_TC_OPEN = f"<{_TC}>"
_TC_CLOSE = f"</{_TC}>"
_LEAK_RE = re.compile(
    r"<\s*/?\s*tool_call\s*>|]\s*<\]\s*\w+\s*\[>|\[<\s*/?\s*tool_call|<\|[a-z_]+\|>",
    re.IGNORECASE,
)

_TOOLCALL_BLOCK_RE = re.compile(
    re.escape(_TC_OPEN) + r"\s*(.*?)\s*" + re.escape(_TC_CLOSE),
    re.DOTALL | re.IGNORECASE,
)


def reply_leak_category(text: str | None) -> str | None:
    """Classify raw tool-call or special-token leakage in a model reply."""
    if not text:
        return None
    if "<tool_call" in text.lower():
        return "raw_tool_call_tokens"
    if _LEAK_RE.search(text):
        return "malformed_special_tokens"
    return None


def _extract_text_tool_calls(content: str) -> tuple[list[dict[str, Any]] | None, str]:
    """Normalize tool calls the model wrote as plain text blocks instead of the
    structured tool_calls field. Returns (None, content) when a block exists but
    is unusable, so the caller treats the whole attempt as failed; otherwise
    (calls, cleaned_text) with the raw blocks stripped from the reply."""
    blocks = _TOOLCALL_BLOCK_RE.findall(content or "")
    if not blocks:
        if "<tool_call" in (content or "").lower():
            return None, content
        return [], content or ""
    calls: list[dict[str, Any]] = []
    for index, block in enumerate(blocks):
        try:
            parsed = json.loads(block)
        except Exception:
            return None, content
        if not isinstance(parsed, dict):
            return None, content
        raw_name = (
            parsed.get("tool")
            or parsed.get("name")
            or parsed.get("tool_name")
            or (parsed.get("function") or {}).get("name")
        )
        args = parsed.get("arguments", parsed.get("args", parsed.get("parameters")))
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except Exception:
                args = {}
        if not isinstance(raw_name, str) or not raw_name.strip():
            return None, content
        calls.append(
            {
                "id": f"textcall_{index}",
                "type": "function",
                "function": {
                    "name": raw_name.strip(),
                    "arguments": json.dumps(args if isinstance(args, dict) else {}, ensure_ascii=False),
                },
            }
        )
    cleaned = _TOOLCALL_BLOCK_RE.sub(" ", content).strip()
    return calls, cleaned


@dataclass
class ModelSlot:
    index: int
    model_id: str
    api_key: str
    window: deque[float] = field(default_factory=deque)
    cooldown_until: float = 0.0
    disabled: bool = False
    last_error: str = ""
    consecutive_failures: int = 0
    probe_in_flight: bool = False
    attempts: int = 0
    successes: int = 0
    failures: int = 0
    last_success: float = 0.0
    last_used: float = 0.0

    def prune(self, now: float, window_seconds: float) -> None:
        cutoff = now - window_seconds
        while self.window and self.window[0] < cutoff:
            self.window.popleft()

    def available(self, now: float, window_seconds: float, rpm: int) -> bool:
        if self.disabled:
            return False
        if now < self.cooldown_until:
            return False
        self.prune(now, window_seconds)
        return len(self.window) < rpm

    def record(self, now: float) -> None:
        self.window.append(now)

    def state(self, now: float, window_seconds: float, rpm: int) -> str:
        if self.disabled:
            return OPEN
        if now < self.cooldown_until:
            return OPEN
        self.prune(now, window_seconds)
        if self.consecutive_failures and now >= self.cooldown_until:
            return HALF_OPEN
        if self.successes and not self.consecutive_failures and self.failures:
            return RECOVERED
        if rpm and len(self.window) >= max(1, int(rpm * 0.9)):
            return DEGRADED
        return HEALTHY


class NvidiaRouter:
    """Equal-priority rotation across NVIDIA Build models with a rolling RPM window.

    No slot is a permanent primary or backup. The router keeps a sticky model:
    while it stays available it keeps serving, so an ongoing task or stream is
    never interrupted just to spread load. When a new selection is needed
    (first request, or the sticky model rate-limited/cooled down), the
    least-recently-used eligible slot is chosen, which rotates opportunity
    fairly across all four. Failover happens only on genuine failure and, for
    streams, only before the first user-visible token. Each slot tracks its
    own RPM window, cooldown (honouring Retry-After) and circuit-breaker
    state; a recovered slot simply becomes eligible again.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._dedupe: dict[str, dict[str, Any]] = {}
        self._slots: list[ModelSlot] = []
        self._sticky: str = ""
        self._build()

    def _build(self) -> None:
        entries = load_registry()
        slots: list[ModelSlot] = []
        if entries:
            for entry in entries:
                index = int(entry.get("slot") or entry.get("priority") or 0)
                if index <= 0:
                    continue
                # Values still resolve through settings, so environment overrides
                # keep working exactly as before; the registry supplies the
                # default and the key REFERENCE name.
                model_id = getattr(settings, f"nvidia_model_{index}", "") or str(entry.get("model") or "")
                api_key = getattr(settings, f"nvidia_key_{index}", "")
                if not model_id or not api_key:
                    continue
                slots.append(ModelSlot(index=index, model_id=model_id, api_key=api_key))
        else:
            # Legacy positional fallback: identical to the pre-registry behaviour.
            keys = [
                settings.nvidia_key_1,
                settings.nvidia_key_2,
                settings.nvidia_key_3,
                settings.nvidia_key_4,
            ]
            models = [
                settings.nvidia_model_1,
                settings.nvidia_model_2,
                settings.nvidia_model_3,
                settings.nvidia_model_4,
            ]
            for index, (model_id, api_key) in enumerate(zip(models, keys), start=1):
                if not model_id or not api_key:
                    continue
                slots.append(ModelSlot(index=index, model_id=model_id, api_key=api_key))
        self._slots = slots
        configured = [slot.api_key for slot in slots if slot.api_key]
        _log(
            "router_built",
            slots=len(slots),
            distinct_keys=len(set(configured)),
            equal_priority=True,
            source="registry" if entries else "legacy",
        )

    @property
    def enabled(self) -> bool:
        return bool(settings.nvidia_enabled and self._slots)

    def slots(self) -> list[ModelSlot]:
        return list(self._slots)

    def status(self) -> list[dict[str, Any]]:
        now = time.time()
        window = settings.nvidia_window
        rpm = settings.nvidia_rpm
        out: list[dict[str, Any]] = []
        for slot in self._slots:
            slot.prune(now, window)
            out.append(
                {
                    "priority": slot.index,
                    "model": slot.model_id,
                    "state": slot.state(now, window, rpm),
                    "in_window": len(slot.window),
                    "rpm_limit": rpm,
                    "cooldown_s": max(0, round(slot.cooldown_until - now, 1)),
                    "timeout_s": self._timeout(slot),
                    "disabled": slot.disabled,
                    "available": slot.available(now, window, rpm),
                    "attempts": slot.attempts,
                    "successes": slot.successes,
                    "failures": slot.failures,
                    "tool_support": TOOL_SUPPORT.get(slot.model_id, "unknown"),
                    "last_error": slot.last_error,
                    "sticky": slot.model_id == self._sticky,
                }
            )
        return out

    def _cooldown_from_headers(self, headers: httpx.Headers, now: float, slot: ModelSlot) -> float:
        retry_after = headers.get("retry-after")
        if retry_after:
            text = retry_after.strip()
            try:
                return now + max(0.0, float(text))
            except ValueError:
                try:
                    when = parsedate_to_datetime(text)
                    if when is not None:
                        return max(now, when.timestamp())
                except (TypeError, ValueError):
                    pass
        for name in ("x-ratelimit-reset-requests", "x-ratelimit-reset-tokens", "x-ratelimit-reset"):
            value = headers.get(name)
            if not value:
                continue
            text = value.strip().lower()
            try:
                if text.endswith("ms"):
                    return now + float(text[:-2]) / 1000.0
                if text.endswith("s"):
                    return now + float(text[:-1])
                if text.endswith("m"):
                    return now + float(text[:-1]) * 60.0
                return now + float(text)
            except ValueError:
                continue
        return now + self._cooldown(slot)

    def _timeout(self, slot: ModelSlot) -> float:
        values = settings.nvidia_timeouts
        if 1 <= slot.index <= len(values):
            return values[slot.index - 1]
        return settings.nvidia_timeout

    def _cooldown(self, slot: ModelSlot) -> float:
        values = settings.nvidia_cooldowns
        if 1 <= slot.index <= len(values):
            return values[slot.index - 1]
        return settings.nvidia_cooldown

    async def _pick(self, exclude: set[str] | None = None) -> ModelSlot | None:
        now = time.time()
        window = settings.nvidia_window
        rpm = settings.nvidia_rpm
        skip = exclude or set()
        async with self._lock:
            candidates = []
            for slot in self._slots:
                if slot.model_id in skip or slot.disabled:
                    continue
                if not slot.available(now, window, rpm):
                    continue
                if slot.consecutive_failures and slot.probe_in_flight:
                    continue
                candidates.append(slot)
            if not candidates:
                return None
            chosen: ModelSlot | None = None
            if self._sticky:
                for slot in candidates:
                    if slot.model_id == self._sticky:
                        chosen = slot
                        break
            if chosen is None:
                chosen = min(candidates, key=lambda s: (s.last_used, s.index))
            if chosen.consecutive_failures:
                chosen.probe_in_flight = True
                _log("half_open_probe", priority=chosen.index)
            chosen.record(now)
            chosen.last_used = now
            chosen.attempts += 1
            return chosen
        return None

    async def _earliest_wait(self) -> float:
        now = time.time()
        window = settings.nvidia_window
        rpm = settings.nvidia_rpm
        waits: list[float] = []
        async with self._lock:
            for slot in self._slots:
                if slot.disabled:
                    continue
                if now < slot.cooldown_until:
                    waits.append(slot.cooldown_until - now)
                    continue
                slot.prune(now, window)
                if len(slot.window) >= rpm and slot.window:
                    waits.append(max(0.0, slot.window[0] + window - now))
        if not waits:
            return 0.0
        return max(0.0, min(waits))

    async def _penalise(self, slot: ModelSlot, seconds: float, reason: str) -> None:
        async with self._lock:
            slot.cooldown_until = max(slot.cooldown_until, time.time() + seconds)
            slot.last_error = reason
            slot.consecutive_failures += 1
            slot.failures += 1
            slot.probe_in_flight = False

    async def _disable(self, slot: ModelSlot, reason: str) -> None:
        async with self._lock:
            slot.disabled = True
            slot.last_error = reason
            slot.consecutive_failures += 1
            slot.failures += 1
            slot.probe_in_flight = False

    async def _record_success(self, slot: ModelSlot) -> None:
        async with self._lock:
            slot.successes += 1
            slot.consecutive_failures = 0
            slot.last_success = time.time()
            slot.probe_in_flight = False
            self._sticky = slot.model_id

    def _payload(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        body: dict[str, Any] = {"messages": messages, "stream": False}
        if kwargs.get("temperature") is not None:
            body["temperature"] = kwargs["temperature"]
        if kwargs.get("max_tokens"):
            body["max_tokens"] = kwargs["max_tokens"]
        if kwargs.get("tools"):
            body["tools"] = kwargs["tools"]
        if kwargs.get("tool_choice"):
            body["tool_choice"] = kwargs["tool_choice"]
        return body

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        dedupe_key: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Return {'reply', 'model', 'error', 'tool_calls'} without leaking model names."""
        if not self.enabled:
            return {"reply": None, "model": None, "error": "router disabled", "tool_calls": []}
        if dedupe_key:
            cached = self._dedupe.get(dedupe_key)
            if cached is not None:
                _log("dedupe_hit", key=dedupe_key[:24])
                return dict(cached)
        deadline: float | None = None
        attempts = 0
        max_attempts = max(1, settings.nvidia_max_attempts)
        seen: set[str] = set()
        while attempts < max_attempts:
            slot = await self._pick(seen)
            if slot is None:
                if deadline is None:
                    deadline = time.time() + settings.nvidia_queue_timeout
                wait = await self._earliest_wait()
                if wait <= 0 or time.time() >= deadline:
                    break
                _log("queue_wait", seconds=round(wait, 2))
                await asyncio.sleep(min(wait, max(0.0, deadline - time.time())))
                seen.clear()
                continue
            attempts += 1
            seen.add(slot.model_id)
            try:
                async with httpx.AsyncClient(timeout=self._timeout(slot)) as client:
                    response = await client.post(
                        f"{settings.nvidia_base_url}/chat/completions",
                        headers={
                            "Authorization": f"Bearer {slot.api_key}",
                            "Content-Type": "application/json",
                        },
                        json={**self._payload(messages, **kwargs), "model": slot.model_id},
                    )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                _log("network_error", priority=slot.index, error=type(exc).__name__)
                await self._penalise(slot, self._cooldown(slot), type(exc).__name__)
                continue
            if response.status_code == 200:
                try:
                    data = response.json()
                except Exception:
                    _log("malformed_output", priority=slot.index, category="non_json_body", attempts=attempts)
                    await self._penalise(slot, self._cooldown(slot), "non_json_body")
                    continue
                choice = (data.get("choices") or [{}])[0]
                message = choice.get("message") or {}
                content = message.get("content") or ""
                calls = message.get("tool_calls") or []
                recovered, cleaned = _extract_text_tool_calls(str(content))
                leak = None
                if recovered is None:
                    # A tool-call block exists but is unparseable or unclosed.
                    leak = reply_leak_category(str(content)) or "unparseable_tool_call_block"
                else:
                    content = cleaned
                    if not str(content).strip() and not calls and not recovered:
                        leak = "empty_output"
                    elif not recovered and reply_leak_category(str(content)):
                        leak = reply_leak_category(str(content))
                if leak is not None:
                    _log("malformed_output", priority=slot.index, category=leak, attempts=attempts)
                    await self._penalise(slot, self._cooldown(slot), leak)
                    continue
                if recovered:
                    calls = list(calls) + recovered
                await self._record_success(slot)
                _log("success", priority=slot.index, attempts=attempts)
                result = {
                    "reply": content,
                    "model": slot.model_id,
                    "error": None,
                    "tool_calls": calls,
                    "finish_reason": choice.get("finish_reason"),
                }
                if dedupe_key:
                    self._dedupe[dedupe_key] = dict(result)
                    if len(self._dedupe) > 512:
                        self._dedupe.pop(next(iter(self._dedupe)))
                return result
            status = response.status_code
            body = response.text[:300]
            if status in AUTH_STATUS:
                _log("auth_error", priority=slot.index, status=status)
                await self._disable(slot, f"auth {status}")
                continue
            if status in BILLING_STATUS:
                _log("billing_error", priority=slot.index, status=status)
                await self._disable(slot, f"billing {status}")
                continue
            if status in BAD_REQUEST_STATUS:
                _log("bad_request", priority=slot.index, status=status)
                return {"reply": None, "model": slot.model_id, "error": f"bad request {status}", "tool_calls": []}
            if status in FAILOVER_STATUS:
                until = self._cooldown_from_headers(response.headers, time.time(), slot)
                seconds = max(0.0, until - time.time())
                _log("failover", priority=slot.index, status=status, cooldown=round(seconds, 1))
                await self._penalise(slot, seconds, f"http {status}")
                continue
            _log("unexpected_status", priority=slot.index, status=status, body=body)
            await self._penalise(slot, self._cooldown(slot), f"http {status}")
        _log("exhausted", attempts=attempts, models=sorted(seen))
        return {"reply": None, "model": None, "error": "all models unavailable", "tool_calls": []}

    async def stream(
        self,
        messages: list[dict[str, Any]],
        **kwargs: Any,
    ) -> Any:
        """Yield ('delta', text) then ('done', meta). Silent about which model served.

        Failover happens only before the first user-visible token. Once a delta
        has been emitted the stream is never replayed, so text cannot duplicate.
        """
        if not self.enabled:
            yield ("error", "router disabled")
            return
        deadline: float | None = None
        attempts = 0
        max_attempts = max(1, settings.nvidia_max_attempts)
        seen: set[str] = set()
        while attempts < max_attempts:
            slot = await self._pick(seen)
            if slot is None:
                if deadline is None:
                    deadline = time.time() + settings.nvidia_queue_timeout
                wait = await self._earliest_wait()
                if wait <= 0 or time.time() >= deadline:
                    break
                _log("queue_wait_stream", seconds=round(wait, 2))
                await asyncio.sleep(min(wait, max(0.0, deadline - time.time())))
                seen.clear()
                continue
            attempts += 1
            seen.add(slot.model_id)
            body = {**self._payload(messages, **kwargs), "model": slot.model_id, "stream": True}
            emitted = False
            try:
                async with httpx.AsyncClient(timeout=self._timeout(slot)) as client:
                    async with client.stream(
                        "POST",
                        f"{settings.nvidia_base_url}/chat/completions",
                        headers={
                            "Authorization": f"Bearer {slot.api_key}",
                            "Content-Type": "application/json",
                        },
                        json=body,
                    ) as response:
                        if response.status_code != 200:
                            await response.aread()
                            status = response.status_code
                            if status in FAILOVER_STATUS:
                                until = self._cooldown_from_headers(response.headers, time.time(), slot)
                                _log("failover_stream", priority=slot.index, status=status)
                                await self._penalise(slot, max(0.0, until - time.time()), f"http {status}")
                                continue
                            if status in AUTH_STATUS or status in BILLING_STATUS:
                                _log("disable_stream", priority=slot.index, status=status)
                                await self._disable(slot, f"http {status}")
                                continue
                            _log("bad_request_stream", priority=slot.index, status=status)
                            yield ("error", f"bad request {status}")
                            return
                        prefix = ""
                        prefix_checked = False
                        failed = False
                        async for line in response.aiter_lines():
                            if not line or not line.startswith("data:"):
                                continue
                            chunk = line[5:].strip()
                            if chunk == "[DONE]":
                                break
                            try:
                                parsed = json.loads(chunk)
                            except json.JSONDecodeError:
                                continue
                            delta = ((parsed.get("choices") or [{}])[0].get("delta") or {}).get("content")
                            if not delta:
                                continue
                            if not prefix_checked:
                                # Hold the first few characters back so a reply that
                                # opens with raw tool-call or special-token garbage
                                # can fail over BEFORE any token is user-visible.
                                prefix += delta
                                if len(prefix) < 40 and not prefix.endswith("\n"):
                                    continue
                                if reply_leak_category(prefix):
                                    failed = True
                                    break
                                prefix_checked = True
                                emitted = True
                                yield ("delta", prefix)
                                prefix = ""
                                continue
                            emitted = True
                            yield ("delta", delta)
                        if failed:
                            _log(
                                "malformed_output_stream",
                                priority=slot.index,
                                category=reply_leak_category(prefix) or "raw_tool_call_tokens",
                                attempts=attempts,
                            )
                            await self._penalise(slot, self._cooldown(slot), "malformed output")
                            continue
                        if prefix:
                            if reply_leak_category(prefix):
                                _log(
                                    "malformed_output_stream",
                                    priority=slot.index,
                                    category=reply_leak_category(prefix),
                                    attempts=attempts,
                                )
                                await self._penalise(slot, self._cooldown(slot), "malformed output")
                                continue
                            emitted = True
                            yield ("delta", prefix)
                        if not emitted:
                            _log("empty_output_stream", priority=slot.index, attempts=attempts)
                            await self._penalise(slot, self._cooldown(slot), "empty_output")
                            continue
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                _log("network_error_stream", priority=slot.index, error=type(exc).__name__, emitted=emitted)
                await self._penalise(slot, self._cooldown(slot), type(exc).__name__)
                if emitted:
                    yield ("done", {"model": slot.model_id, "partial": True})
                    return
                continue
            await self._record_success(slot)
            _log("success_stream", priority=slot.index, attempts=attempts)
            yield ("done", {"model": slot.model_id, "partial": False})
            return
        _log("exhausted_stream", attempts=attempts)
        yield ("error", "all models unavailable")


router = NvidiaRouter()
