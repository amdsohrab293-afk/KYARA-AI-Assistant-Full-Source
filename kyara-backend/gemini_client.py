"""Google Gemini master controller adapter.

Translates the internal OpenAI-shaped message/tool format into Gemini's
``generateContent`` request and normalises the reply back into the same shape
``nvidia_router`` produces. Both masters therefore drive the identical tool
loop, execution gateway, policy and idempotency layers.

Keys are read from Windows Credential Manager through ``credsecret`` and never
logged. A second key is used only within its own project quota; it is never
rotated to bypass a rate limit.
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx

import credsecret
import provider_base as pb
from provider_base import MasterSlot

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

_ROLE_MAP = {"assistant": "model", "system": "user", "tool": "user", "user": "user"}


def _to_contents(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    contents: list[dict[str, Any]] = []
    for message in messages:
        role = _ROLE_MAP.get(str(message.get("role") or "user"), "user")
        raw = message.get("content")
        parts: list[dict[str, Any]] = []
        if isinstance(raw, list):
            for part in raw:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text" and part.get("text"):
                    parts.append({"text": str(part["text"])})
                elif part.get("type") in {"image_url", "media_url"}:
                    key_name = "image_url" if part.get("type") == "image_url" else "media_url"
                    url = str((part.get(key_name) or {}).get("url") or "")
                    if url.startswith("data:") and ";base64," in url:
                        header, b64 = url.split(";base64,", 1)
                        mime = header[5:] or "image/png"
                        parts.append({"inline_data": {"mime_type": mime, "data": b64}})
        else:
            text = str(raw or "")
            if text:
                parts.append({"text": text})
        if not parts:
            continue
        if contents and contents[-1]["role"] == role:
            contents[-1]["parts"].extend(parts)
        else:
            contents.append({"role": role, "parts": parts})
    return contents or [{"role": "user", "parts": [{"text": ""}]}]


def _to_declarations(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    declarations: list[dict[str, Any]] = []
    for tool in tools or []:
        fn = tool.get("function") or {}
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        params = fn.get("parameters")
        entry: dict[str, Any] = {"name": name, "description": str(fn.get("description") or "")}
        if isinstance(params, dict) and params:
            entry["parameters"] = params
        declarations.append(entry)
    return declarations


def _normalise_calls(parts: list[Any]) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    for index, part in enumerate(parts):
        if not isinstance(part, dict):
            continue
        call = part.get("functionCall")
        if not isinstance(call, dict):
            continue
        name = str(call.get("name") or "").strip()
        if not name:
            continue
        args = call.get("args")
        calls.append(
            {
                "id": f"gem_{index}",
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(args if isinstance(args, dict) else {}, ensure_ascii=False),
                },
            }
        )
    return calls


class GeminiMaster:
    """One Gemini master endpoint behind the shared slot accounting."""

    provider = "gemini"

    def __init__(self, slot: MasterSlot, base_url: str = DEFAULT_BASE_URL) -> None:
        self.slot = slot
        self.base_url = base_url.rstrip("/")

    def _key(self) -> dict[str, Any]:
        return credsecret.read_secret(self.slot.credential_ref)

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
        max_tokens: int | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        now = time.time()
        if not self.slot.available(now):
            return {
                "reply": None,
                "model": self.slot.model_id,
                "error": "slot unavailable",
                "tool_calls": [],
                "finish_reason": None,
                "provider": self.provider,
                "skipped": True,
            }

        key = self._key()
        if not key.get("ok"):
            self.slot.disable("credential unavailable")
            return {
                "reply": None,
                "model": self.slot.model_id,
                "error": "credential unavailable",
                "tool_calls": [],
                "finish_reason": None,
                "provider": self.provider,
                "auth_failed": True,
            }

        body: dict[str, Any] = {"contents": _to_contents(messages)}
        declarations = _to_declarations(tools)
        if declarations:
            body["tools"] = [{"functionDeclarations": declarations}]
        generation: dict[str, Any] = {}
        if max_tokens:
            generation["maxOutputTokens"] = max_tokens
        if kwargs.get("temperature") is not None:
            generation["temperature"] = kwargs["temperature"]
        if generation:
            body["generationConfig"] = generation

        url = f"{self.base_url}/models/{self.slot.model_id}:generateContent"
        headers = {"Content-Type": "application/json", "x-goog-api-key": key["secret"]}
        self.slot.record_use(now)

        try:
            async with httpx.AsyncClient(timeout=self.slot.timeout) as client:
                response = await client.post(url, json=body, headers=headers)
        except httpx.TimeoutException:
            self.slot.record_failure(time.time(), "timeout")
            return {
                "reply": None,
                "model": self.slot.model_id,
                "error": "timeout",
                "tool_calls": [],
                "finish_reason": None,
                "provider": self.provider,
                "retryable": True,
            }
        except httpx.HTTPError as exc:
            self.slot.record_failure(time.time(), f"{type(exc).__name__}")
            return {
                "reply": None,
                "model": self.slot.model_id,
                "error": "network error",
                "tool_calls": [],
                "finish_reason": None,
                "provider": self.provider,
                "retryable": True,
            }

        status = response.status_code
        if status in pb.AUTH_STATUS:
            self.slot.disable(f"auth {status}")
            return {
                "reply": None,
                "model": self.slot.model_id,
                "error": "authentication failed",
                "status": status,
                "tool_calls": [],
                "finish_reason": None,
                "provider": self.provider,
                "auth_failed": True,
            }
        if status in pb.FAILOVER_STATUS:
            wait = pb.retry_after_seconds(response.headers)
            self.slot.record_failure(time.time(), f"status {status}", wait)
            return {
                "reply": None,
                "model": self.slot.model_id,
                "error": f"status {status}",
                "status": status,
                "tool_calls": [],
                "finish_reason": None,
                "provider": self.provider,
                "retryable": True,
            }
        if status in pb.BAD_REQUEST_STATUS:
            return {
                "reply": None,
                "model": self.slot.model_id,
                "error": f"bad request {status}",
                "status": status,
                "tool_calls": [],
                "finish_reason": None,
                "provider": self.provider,
            }
        if status != 200:
            self.slot.record_failure(time.time(), f"status {status}")
            return {
                "reply": None,
                "model": self.slot.model_id,
                "error": f"status {status}",
                "status": status,
                "tool_calls": [],
                "finish_reason": None,
                "provider": self.provider,
                "retryable": True,
            }

        try:
            data = response.json()
        except Exception:
            self.slot.record_failure(time.time(), "non-json body")
            return {
                "reply": None,
                "model": self.slot.model_id,
                "error": "malformed response",
                "status": status,
                "tool_calls": [],
                "finish_reason": None,
                "provider": self.provider,
                "retryable": True,
            }

        candidates = data.get("candidates") or []
        if not candidates:
            self.slot.record_failure(time.time(), "empty candidates")
            return {
                "reply": None,
                "model": self.slot.model_id,
                "error": "empty response",
                "status": status,
                "tool_calls": [],
                "finish_reason": None,
                "provider": self.provider,
                "retryable": True,
            }

        candidate = candidates[0] or {}
        parts = (candidate.get("content") or {}).get("parts") or []
        texts = [
            str(part.get("text", ""))
            for part in parts
            if isinstance(part, dict) and part.get("text")
        ]
        reply = "\n".join(texts).strip() or None
        calls = _normalise_calls(parts)

        if not reply and not calls:
            self.slot.record_failure(time.time(), "empty output")
            return {
                "reply": None,
                "model": self.slot.model_id,
                "error": "empty output",
                "status": status,
                "tool_calls": [],
                "finish_reason": None,
                "provider": self.provider,
                "retryable": True,
            }

        self.slot.record_success(time.time())
        return {
            "reply": reply,
            "model": self.slot.model_id,
            "error": None,
            "status": status,
            "tool_calls": calls,
            "finish_reason": candidate.get("finishReason"),
            "provider": self.provider,
        }
