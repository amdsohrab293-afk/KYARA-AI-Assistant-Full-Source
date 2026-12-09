from __future__ import annotations

import json
from typing import Any

import nvidia_router
import tools
from config import settings

MAX_ROUNDS = 4


def _normalise_calls(raw: Any) -> list[dict[str, Any]]:
    """Normalise provider tool_calls into one internal shape."""
    calls: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return calls
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        function = item.get("function") or {}
        if not isinstance(function, dict):
            continue
        name = str(function.get("name") or "").strip()
        if not name:
            continue
        arguments, problem = tools.parse_arguments(function.get("arguments"))
        calls.append(
            {
                "id": str(item.get("id") or f"call_{index}"),
                "name": name,
                "arguments": arguments,
                "parse_error": problem,
            }
        )
    return calls


async def run(
    messages: list[dict[str, Any]],
    *,
    state: tools.ExecutionState | None = None,
    max_rounds: int | None = None,
) -> dict[str, Any]:
    """Drive the model -> tool -> model loop with failover-safe execution.

    Returns {'reply', 'error', 'tool_calls', 'rounds'}. Tool results are reused
    across model switches, so a provider failure after execution never repeats
    a side effect.
    """
    ledger = state or tools.ExecutionState()
    rounds_limit = max(1, max_rounds or settings.tools_max_rounds or MAX_ROUNDS)
    conversation = list(messages)
    executed_total = 0
    side_effects = 0
    denied: set[str] = set()

    for round_index in range(rounds_limit):
        result = await nvidia_router.router.complete(
            conversation,
            tools=tools.specs() if settings.tools_enabled else None,
            tool_choice="auto" if settings.tools_enabled else None,
            max_tokens=1024,
        )
        if result["error"]:
            return {
                "reply": None,
                "error": result["error"],
                "tool_calls": executed_total,
                "side_effects": side_effects,
                "rounds": round_index + 1,
            }

        calls = _normalise_calls(result.get("tool_calls"))
        if not calls:
            if result.get("finish_reason") == "length":
                return {
                    "reply": None,
                    "error": "content too long for the tool path; falling back to streaming",
                    "tool_calls": executed_total,
                    "side_effects": side_effects,
                    "rounds": round_index + 1,
                }
            return {
                "reply": result["reply"],
                "error": None,
                "tool_calls": executed_total,
                "side_effects": side_effects,
                "rounds": round_index + 1,
            }

        conversation.append(
            {
                "role": "assistant",
                "content": result["reply"] or "",
                "tool_calls": [
                    {
                        "id": call["id"],
                        "type": "function",
                        "function": {
                            "name": call["name"],
                            "arguments": json.dumps(call["arguments"], ensure_ascii=False),
                        },
                    }
                    for call in calls
                ],
            }
        )

        for call in calls:
            if call["parse_error"]:
                outcome = tools.ToolResult(
                    call["id"],
                    call["name"],
                    False,
                    json.dumps({"ok": False, "error": call["parse_error"]}),
                    call["parse_error"],
                )
            elif call["name"] in denied:
                message = f"{call['name']} was already denied this turn; it was not executed again"
                outcome = tools.ToolResult(
                    call["id"],
                    call["name"],
                    False,
                    json.dumps({"ok": False, "error": message, "approval": "denied_earlier"}),
                    message,
                )
            else:
                outcome = await ledger.run(call["id"], call["name"], call["arguments"])
                if '"approval": "denied_or_timeout"' in outcome.content:
                    denied.add(call["name"])
                elif outcome.ok and tools.REGISTRY.get(call["name"]) is not None:
                    if tools.REGISTRY[call["name"]].side_effecting:
                        side_effects += 1
            executed_total += 1
            conversation.append(
                {"role": "tool", "tool_call_id": outcome.call_id or call["id"], "content": outcome.content}
            )

    return {
        "reply": None,
        "error": f"tool call limit reached after {rounds_limit} rounds",
        "tool_calls": executed_total,
        "side_effects": side_effects,
        "rounds": rounds_limit,
    }
