"""OpenAI master controller adapter.

Speaks the official OpenAI Chat Completions API and normalises the response
into the same internal shape ``nvidia_router`` already produces, so the tool
loop, execution gateway, policy and idempotency layers need no changes.

The API key is read from Windows Credential Manager through ``credsecret`` and
is never logged, stored or echoed.
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx

import credsecret
import provider_base as pb
from provider_base import MasterSlot

DEFAULT_BASE_URL = "https://api.openai.com/v1"


def _normalise_tool_calls(raw: Any) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return calls
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        fn = item.get("function") or {}
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        args = fn.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except Exception:
                args = {}
        calls.append(
            {
                "id": str(item.get("id") or f"oai_{index}"),
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(args if isinstance(args, dict) else {}, ensure_ascii=False),
                },
            }
        )
    return calls


class OpenAIMaster:
    """One OpenAI master endpoint behind the shared slot accounting."""

    provider = "openai"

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

        body: dict[str, Any] = {"model": self.slot.model_id, "messages": messages}
        if tools:
            body["tools"] = tools
        if tool_choice:
            body["tool_choice"] = tool_choice
        if max_tokens:
            body["max_tokens"] = max_tokens
        if kwargs.get("temperature") is not None:
            body["temperature"] = kwargs["temperature"]

        headers = {
            "Authorization": f"Bearer {key['secret']}",
            "Content-Type": "application/json",
        }
        self.slot.record_use(now)

        try:
            async with httpx.AsyncClient(timeout=self.slot.timeout) as client:
                response = await client.post(
                    f"{self.base_url}/chat/completions", json=body, headers=headers
                )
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

        choices = data.get("choices") or []
        if not choices:
            self.slot.record_failure(time.time(), "empty choices")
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

        choice = choices[0] or {}
        message = choice.get("message") or {}
        reply = message.get("content")
        if isinstance(reply, list):
            reply = " ".join(
                str(part.get("text", "")) for part in reply if isinstance(part, dict)
            )
        calls = _normalise_tool_calls(message.get("tool_calls"))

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
            "status": status,
            "reply": reply,
            "model": self.slot.model_id,
            "error": None,
            "tool_calls": calls,
            "finish_reason": choice.get("finish_reason"),
            "provider": self.provider,
        }
