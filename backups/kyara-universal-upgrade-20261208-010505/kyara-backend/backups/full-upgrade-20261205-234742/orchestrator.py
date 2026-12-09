"""Unified orchestration layer for the dual master controllers.

OpenAI and Gemini are equal masters: neither is a fallback slot for the other.
Selection is task-based and sticky while healthy. When a master genuinely fails
the next eligible master is tried, and only then do the NVIDIA specialists take
over. Specialists remain available to both masters through ``nvidia_router``.

The public ``complete``/``stream`` shape matches ``nvidia_router`` exactly, so
``tool_loop`` and every downstream layer (execution gateway, policy, approval,
idempotency, task engine) are untouched.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

import provider_base as pb
from provider_base import MasterSlot

REGISTRY_PATH = Path(__file__).resolve().parent / "data" / "models.json"

# Task classes that justify a master over a specialist, and vice versa.
_COMPLEX_HINTS = (
    "plan", "step by step", "multi", "organise", "organize", "compare", "analyse",
    "analyze", "research", "explain why", "design", "architecture", "debug",
    "troubleshoot", "workflow", "pipeline", "strategy", "summarise", "summarize",
)
_CODING_HINTS = ("code", "function", "script", "refactor", "bug", "traceback", "regex", "sql")


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(os.environ.get(name, "") or default))
    except (TypeError, ValueError):
        return default


def _load_registry() -> dict[str, Any]:
    try:
        return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"providers": {}, "models": []}


def classify_task(messages: list[dict[str, Any]]) -> str:
    """Cheap deterministic task class — no model call."""
    text = " ".join(
        str(m.get("content") or "") for m in messages[-3:] if isinstance(m, dict)
    ).lower()
    if any(hint in text for hint in _CODING_HINTS):
        return "coding"
    if any(hint in text for hint in _COMPLEX_HINTS):
        return "complex"
    return "normal"


def select_capabilities(
    user_text: str,
    messages: list[dict[str, Any]] | None = None,
    screen_context: str = "",
) -> dict[str, Any]:
    """Select required capabilities, execution strategy, and verification plan."""
    low = (user_text or "").lower()
    apps: list[str] = []
    caps: list[str] = ["reasoning", "tools"]
    if any(k in low for k in ("whatsapp", "wa ")):
        apps.append("whatsapp")
        caps.extend(["uia", "keyboard", "mouse"])
    if any(k in low for k in ("chrome", "edge", "browser", "http://", "https://", "website", "url", "search")):
        apps.append("browser")
        caps.extend(["browser", "vision"])
    if any(k in low for k in ("file", "folder", "directory", "notepad", "word", "excel", "explorer", "settings")):
        apps.append("desktop_app")
        caps.extend(["uia", "files"])
    if any(k in low for k in ("screen", "window", "button", "click", "dialog", "icon", "see", "dekho", "ui")):
        caps.extend(["vision", "uia", "mouse"])
    if any(k in low for k in ("command", "terminal", "powershell", "cmd", "script", "python")):
        apps.append("terminal")
        caps.append("terminal")

    dedup_caps = list(dict.fromkeys(caps))
    prefer_vision = "vision" in dedup_caps or (not apps and len(low) > 20)
    if "whatsapp" in apps and ("save" in low or "add" in low) and any(k in low for k in ("send", "bhejo", "message", "msg")):
        strategy = "multistep_observe_act_verify"
        verification = "read_back_form_and_search_then_confirm_send"
    elif "whatsapp" in apps or "desktop_app" in apps or prefer_vision:
        strategy = "observe_act_verify"
        verification = "ui_readback_or_screen_state_check"
    else:
        strategy = "adaptive_tool_selection"
        verification = "tool_output_check"

    return {
        "goal": (user_text or "").strip()[:200],
        "apps": apps or ["general"],
        "capabilities": dedup_caps,
        "prefer_vision": prefer_vision,
        "strategy": strategy,
        "verification": verification,
        "has_screen_context": bool(screen_context),
    }


class Orchestrator:
    """Equal masters, shared specialists, bounded failover."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._masters: list[Any] = []
        self._slots: dict[str, MasterSlot] = {}
        self._sticky: str = ""
        self._build()

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        registry = _load_registry()
        providers = registry.get("providers") or {}
        models = registry.get("models") or []

        from openai_client import OpenAIMaster
        from gemini_client import GeminiMaster

        masters: list[Any] = []
        slots: dict[str, MasterSlot] = {}
        for entry in models:
            if str(entry.get("tier") or "") != "master":
                continue
            if not entry.get("enabled", True):
                continue
            provider = str(entry.get("provider") or "")
            provider_cfg = providers.get(provider) or {}
            model_id = str(
                os.environ.get(str(entry.get("model_ref") or ""), "")
                or entry.get("model") or ""
            )
            if not model_id:
                continue
            slot = MasterSlot(
                index=int(entry.get("slot") or 0),
                slot_id=str(entry.get("id") or model_id),
                provider=provider,
                model_id=model_id,
                credential_ref=str(entry.get("credential_ref") or ""),
                rpm=_env_int(
                    str(provider_cfg.get("rpm_ref") or ""),
                    int(entry.get("rpm") or provider_cfg.get("rpm_default") or 60),
                ),
                window_seconds=_env_float(
                    str(provider_cfg.get("window_ref") or ""),
                    float(provider_cfg.get("window_default") or 60),
                ),
                cooldown_seconds=_env_float(
                    str(entry.get("cooldown_ref") or provider_cfg.get("cooldown_ref") or ""),
                    float(provider_cfg.get("cooldown_default") or 30),
                ),
                timeout=_env_float(
                    str(entry.get("timeout_ref") or provider_cfg.get("timeout_ref") or ""),
                    float(provider_cfg.get("timeout_default") or 60),
                ),
            )
            base_url = str(
                os.environ.get(str(provider_cfg.get("base_url_ref") or ""), "")
                or provider_cfg.get("base_url_default") or ""
            )
            if provider == "openai":
                adapter: Any = OpenAIMaster(slot, base_url or "https://api.openai.com/v1")
            elif provider == "gemini":
                adapter = GeminiMaster(
                    slot, base_url or "https://generativelanguage.googleapis.com/v1beta"
                )
            else:
                continue
            masters.append(adapter)
            slots[slot.slot_id] = slot

        self._masters = masters
        self._slots = slots

    # ---------------------------------------------------------------- helpers
    @property
    def enabled(self) -> bool:
        """Masters only run when explicitly switched on."""
        if not _env_int("KYARA_MASTERS_ENABLED", 0):
            return False
        return bool(self._masters)

    def slots(self) -> list[MasterSlot]:
        return list(self._slots.values())

    def status(self) -> dict[str, Any]:
        now = time.time()
        return {
            "enabled": self.enabled,
            "masters": [slot.status(now) for slot in self._slots.values()],
            "sticky": self._sticky,
            "specialists": "nvidia_router",
        }

    def _order(self, task_class: str) -> list[Any]:
        """Task-based preference order, sticky-first while healthy."""
        now = time.time()
        eligible = [m for m in self._masters if m.slot.available(now)]
        if not eligible:
            return []
        if task_class == "coding":
            # Coding leans on the specialist tier; masters still lead when healthy.
            pass
        sticky = next((m for m in eligible if m.slot.slot_id == self._sticky), None)
        if sticky is not None:
            return [sticky] + [m for m in eligible if m is not sticky]
        return sorted(eligible, key=lambda m: (m.slot.index, m.slot.last_used))

    # --------------------------------------------------------------- complete
    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
        max_tokens: int | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        import nvidia_router

        if not self.enabled:
            return await nvidia_router.router.complete(
                messages, tools=tools, tool_choice=tool_choice, max_tokens=max_tokens, **kwargs
            )

        task_class = classify_task(messages)
        attempts_limit = max(1, _env_int("KYARA_MASTER_ATTEMPTS", 3))
        attempts = 0
        last_error = ""

        for adapter in self._order(task_class):
            if attempts >= attempts_limit:
                break
            attempts += 1
            result = await adapter.complete(
                messages, tools=tools, tool_choice=tool_choice, max_tokens=max_tokens, **kwargs
            )
            import provider_base as _pb

            _pb.log_attempt(
                provider=getattr(adapter, "provider", ""),
                slot_id=adapter.slot.slot_id,
                model=adapter.slot.model_id,
                status=result.get("status"),
                category=str(result.get("error") or "ok"),
                attempt=attempts,
            )
            if result.get("error") is None:
                async with self._lock:
                    self._sticky = adapter.slot.slot_id
                return result
            last_error = str(result.get("error") or "")
            if result.get("auth_failed"):
                continue
            if not result.get("retryable"):
                break

        # Masters exhausted: delegate to the NVIDIA specialist tier.
        specialist = await nvidia_router.router.complete(
            messages, tools=tools, tool_choice=tool_choice, max_tokens=max_tokens, **kwargs
        )
        if specialist.get("error") is None:
            return specialist
        return {
            "reply": None,
            "model": "none",
            "error": last_error or specialist.get("error") or "all models unavailable",
            "tool_calls": [],
            "finish_reason": None,
        }

    async def complete_vision(
        self,
        prompt: str,
        image_b64: str,
        max_tokens: int = 512,
    ) -> dict[str, Any]:
        """Inspect a screenshot using a vision-capable master model."""
        if not image_b64:
            return {"reply": None, "error": "empty screenshot"}
        now = time.time()
        vision_masters = [
            m for m in self._masters
            if m.slot.available(now) and getattr(m, "provider", "") in {"openai", "gemini"}
        ]
        if not vision_masters:
            return {"reply": None, "error": "no vision-capable master available"}
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_b64}"}},
                ],
            }
        ]
        last_err = ""
        for adapter in vision_masters:
            res = await adapter.complete(messages, tools=None, tool_choice=None, max_tokens=max_tokens)
            if res.get("error") is None and res.get("reply"):
                return res
            last_err = str(res.get("error") or "")
        return {"reply": None, "error": last_err or "vision inspection failed"}

    async def complete_media(
        self,
        prompt: str,
        media_b64: str,
        mime_type: str,
        max_tokens: int = 512,
    ) -> dict[str, Any]:
        """Inspect supported audio/video media using a Gemini master (only provider supporting inline audio/video)."""
        if not media_b64 or not mime_type:
            return {"reply": None, "error": "empty media or missing mime_type"}
        now = time.time()
        gemini_masters = [
            m for m in self._masters
            if m.slot.available(now) and getattr(m, "provider", "") == "gemini"
        ]
        if not gemini_masters:
            return {"reply": None, "error": "no audio/video-capable Gemini master available"}
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "media_url", "media_url": {"url": f"data:{mime_type};base64,{media_b64}"}},
                ],
            }
        ]
        last_err = ""
        for adapter in gemini_masters:
            res = await adapter.complete(messages, tools=None, tool_choice=None, max_tokens=max_tokens)
            if res.get("error") is None and res.get("reply"):
                return res
            last_err = str(res.get("error") or "")
        return {"reply": None, "error": last_err or "media understanding failed"}

    # ----------------------------------------------------------------- stream
    async def stream(self, messages: list[dict[str, Any]], **kwargs: Any):
        """Streaming delegates to the specialist tier.

        Master streaming is intentionally not enabled yet: the tool loop's
        stream-safe failover contract is already proven on ``nvidia_router``,
        and changing it without a live smoke test would risk the voice path.
        """
        import nvidia_router

        async for chunk in nvidia_router.router.stream(messages, **kwargs):
            yield chunk


orchestrator = Orchestrator()
