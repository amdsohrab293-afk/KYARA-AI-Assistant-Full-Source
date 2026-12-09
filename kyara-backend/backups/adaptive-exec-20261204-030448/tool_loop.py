from __future__ import annotations

import json
import re
from typing import Any

import nvidia_router
import orchestrator
import policy
import tools
from config import settings

MAX_ROUNDS = 10
MAX_TOOL_CALLS_PER_TURN = 16

_INSPECTION_TOOLS = {
    "pc_win_list",
    "pc_win_inspect",
    "pc_win_controls",
    "pc_win_locate",
    "pc_win_read",
    "pc_screen_understand",
    "pc_screenshot",
    "pc_ocr_status",
    "pc_battery",
    "pc_volume",
    "pc_brightness",
    "pc_ip",
    "pc_os_version",
    "pc_apps",
    "pc_app_list",
    "pc_window",
    "pc_api_list",
}


def _call_signature(name: str, arguments: dict[str, Any]) -> str:
    try:
        args_key = json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        args_key = str(arguments)
    return f"{name}:{args_key}"


async def _synthesise_final_reply(
    conversation: list[dict[str, Any]],
    executed_total: int,
    side_effects: int,
    rounds_used: int,
) -> dict[str, Any] | None:
    """Attempt one tool-free summary turn after actions have already executed."""
    summary_prompt = list(conversation) + [
        {
            "role": "system",
            "content": (
                "Tool budget is exhausted. Do not request any more tools. "
                "Reply concisely to the user based ONLY on the tool results above: "
                "state which actions completed, which failed or remain unverified, "
                "and never fabricate success."
            ),
        }
    ]
    result = await orchestrator.orchestrator.complete(
        summary_prompt,
        tools=None,
        tool_choice=None,
        max_tokens=512,
    )
    if result.get("error"):
        return None
    reply_text = (result.get("reply") or "").strip()
    if not reply_text or _looks_like_tool_json(reply_text) or nvidia_router.reply_leak_category(reply_text):
        return None
    return {
        "reply": reply_text,
        "error": None,
        "tool_calls": executed_total,
        "side_effects": side_effects,
        "rounds": rounds_used,
    }

_REFUSAL_RE = re.compile(
    r"\b(?:cannot|can't|unable to|not able to|impossible|doesn't support|"
    r"does not support|doesn't allow|does not allow|doesn't have|does not have|"
    r"don't have (?:a |any )?tool|do not have (?:a |any )?tool|"
    r"no tool|no option|not supported|not available|not possible|"
    r"manually|you(?:'ll| will)? need to|address book|phone'?s? contacts|"
    r"nahi kar sakti|nahi kar sakta|nahi kar sakte|nahi ho sakta|nahi ho sakti|"
    r"nahi deta|nahi deti|nahi milta|nahi hai|option nahi|available nahi|"
    r"possible nahi|support nahi|karna padega|karna hoga|add nahi|save nahi)\b",
    re.IGNORECASE,
)
_ACTIONABLE_RE = re.compile(
    r"\b(?:open|save|add|send|bhejo|bhej|click|type|likho|likh|create|fill|search|"
    r"find|close|switch|install|download|play|check|inspect|kholo|karo|kar|"
    r"lagao|banao|set|change|scroll|copy|paste|upload|export|daalo|dalo|"
    r"chala|chalao|band|whatsapp|chrome|notepad|screen|window|app|file|folder|"
    r"settings|contact|number|message|msg)\b",
    re.IGNORECASE,
)
_COMPUTER_USE_NUDGE = (
    "You have not inspected the screen or called any computer-use tool yet. "
    "Do not claim impossibility from memory. Use general computer-use tools "
    "(pc_win_list, pc_open_app, pc_win_focus, pc_screen_understand, pc_win_inspect, "
    "pc_click_ui, pc_mouse, pc_win_type, pc_win_keys) in an Observe -> Think -> "
    "Act -> Verify loop on the live application UI. Preserve every user-provided "
    "phone number, name and text verbatim, and only report a blocker if live "
    "inspection confirms one."
)
_UNVERIFIED_BLOCKER_REPLY = (
    "I could not verify whether the application supports this action because no live "
    "window or screen inspection was completed. Please make sure the target window is "
    "open and try again so I can inspect the on-screen controls directly."
)
_DIGIT_SEQ_RE = re.compile(r"\b\d{6,15}\b")


def _latest_user_text(messages: list[dict[str, Any]]) -> str:
    for msg in reversed(messages):
        if isinstance(msg, dict) and msg.get("role") == "user":
            return str(msg.get("content") or "")
    return ""


def _user_digit_sequences(messages: list[dict[str, Any]]) -> set[str]:
    digits: set[str] = set()
    for msg in messages:
        if isinstance(msg, dict) and msg.get("role") == "user":
            digits.update(_DIGIT_SEQ_RE.findall(str(msg.get("content") or "")))
    return digits


def _tool_digit_sequences(messages: list[dict[str, Any]]) -> set[str]:
    digits: set[str] = set()
    for msg in messages:
        if isinstance(msg, dict) and msg.get("role") == "tool":
            digits.update(_DIGIT_SEQ_RE.findall(str(msg.get("content") or "")))
    return digits


def _find_altered_digits(value: Any, allowed_digits: set[str]) -> list[str]:
    """Return any 6-15 digit sequence in ``value`` not present in ``allowed_digits``."""
    if not allowed_digits:
        return []
    found: set[str] = set()

    def _scan(obj: Any) -> None:
        if isinstance(obj, str):
            for seq in _DIGIT_SEQ_RE.findall(obj):
                if seq not in allowed_digits:
                    found.add(seq)
        elif isinstance(obj, dict):
            for v in obj.values():
                _scan(v)
        elif isinstance(obj, (list, tuple)):
            for v in obj:
                _scan(v)

    _scan(value)
    return sorted(found)


def _should_nudge_unverified_refusal(user_text: str, reply_text: str | None) -> bool:
    if not user_text or not reply_text:
        return False
    return bool(_ACTIONABLE_RE.search(user_text) and _REFUSAL_RE.search(reply_text))


_TOOL_ALIASES = {
    "whatsapp_send": "pc_whatsapp_send",
    "whatsapp_compose": "pc_whatsapp_compose",
    "whatsapp_draft": "pc_whatsapp_compose",
    "whatsapp_menu": "pc_whatsapp_menu",
    "whatsapp_open": "pc_whatsapp_open",
}




def _text_calls(text: str | None) -> list[dict[str, Any]]:
    """Recover tool calls the model emitted as plain text instead of tool_calls.

    Supports ``{"tool": name, "arguments": {...}}`` and ``["name", {...}]``
    shapes (optionally fenced). Only calls to registered tools are recovered;
    anything else is left for the leak guard to handle.
    """
    if not text:
        return []
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```[a-zA-Z0-9]*\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped).strip()
    if not (
        (stripped.startswith("{") and stripped.endswith("}"))
        or (stripped.startswith("[") and stripped.endswith("]"))
    ):
        return []
    try:
        parsed = json.loads(stripped)
    except Exception:
        return []
    name = None
    arguments: Any = None
    if isinstance(parsed, dict):
        raw_name = parsed.get("tool") or parsed.get("name") or parsed.get("tool_name")
        if isinstance(raw_name, str):
            name = raw_name
            arguments = parsed.get("arguments", parsed.get("args", parsed.get("parameters", {})))
    elif (
        isinstance(parsed, list)
        and len(parsed) == 2
        and isinstance(parsed[0], str)
        and isinstance(parsed[1], dict)
    ):
        name = parsed[0]
        arguments = parsed[1]
    if not isinstance(name, str):
        return []
    name = _TOOL_ALIASES.get(name.strip(), name.strip())
    if name not in tools.REGISTRY:
        return []
    if not isinstance(arguments, dict):
        arguments = {}
    return [
        {
            "id": f"text_{name}",
            "name": name,
            "arguments": arguments,
            "parse_error": None,
        }
    ]


def _looks_like_tool_json(text: str | None) -> bool:
    """True when a reply is a JSON tool call (object or array shape), not prose."""
    if not text:
        return False
    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            return isinstance(json.loads(stripped), dict)
        except Exception:
            return False
    return bool(_text_calls(text))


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
        name = _TOOL_ALIASES.get(name, name)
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
    engine_task: Any | None = None,
) -> dict[str, Any]:
    """Drive the model -> tool -> model loop with failover-safe execution.

    Returns {'reply', 'error', 'tool_calls', 'rounds'}. Tool results are reused
    across model switches, so a provider failure after execution never repeats
    a side effect. An optional ``engine_task`` adds pause/cancel gates at round
    and step boundaries plus one step per tool call.
    """
    ledger = state or tools.ExecutionState()
    rounds_limit = max(1, max_rounds or settings.tools_max_rounds or MAX_ROUNDS)
    tool_budget = max(MAX_TOOL_CALLS_PER_TURN, rounds_limit * 2)
    conversation = list(messages)
    executed_total = 0
    side_effects = 0
    denied: set[str] = set()
    refusal_nudged = False
    fidelity_nudged = False
    budget_warned = False
    state_epoch = 0
    seen_inspections: dict[str, int] = {}
    seen_failed: dict[str, int] = {}
    last_action_sig = ""
    consecutive_same_action = 0
    no_progress_rounds = 0
    stopped_reason = ""

    for round_index in range(rounds_limit):
        if engine_task is not None:
            await engine_task.gate()
        result = await orchestrator.orchestrator.complete(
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
            recovered = _text_calls(result["reply"])
            if recovered:
                # Model emitted a tool call as TEXT: run it through the normal
                # path so policy, approval and the dedupe ledger all apply,
                # and the raw JSON never reaches the user.
                calls = recovered
        if not calls:
            if result.get("finish_reason") == "length":
                return {
                    "reply": None,
                    "error": "content too long for the tool path; falling back to streaming",
                    "tool_calls": executed_total,
                    "side_effects": side_effects,
                    "rounds": round_index + 1,
                }
            reply_text = result["reply"]
            if _looks_like_tool_json(reply_text):
                # Model emitted a tool-call as TEXT: never show raw JSON to the user.
                return {
                    "reply": None,
                    "error": "the assistant could not complete this request cleanly; please try again",
                    "tool_calls": executed_total,
                    "side_effects": side_effects,
                    "rounds": round_index + 1,
                }
            leak = nvidia_router.reply_leak_category(reply_text)
            if leak:
                # Raw tool-call syntax or special-token garbage: never surface it,
                # report a clean failure so the caller can fail over or recover.
                return {
                    "reply": None,
                    "error": "the assistant could not complete this request cleanly; please try again",
                    "tool_calls": executed_total,
                    "side_effects": side_effects,
                    "rounds": round_index + 1,
                    "leak": leak,
                }
            if (
                settings.tools_enabled
                and executed_total == 0
                and _should_nudge_unverified_refusal(_latest_user_text(conversation), reply_text)
            ):
                if not refusal_nudged and (round_index + 1) < rounds_limit:
                    refusal_nudged = True
                    conversation.append({"role": "assistant", "content": reply_text or ""})
                    conversation.append({"role": "system", "content": _COMPUTER_USE_NUDGE})
                    continue
                reply_text = _UNVERIFIED_BLOCKER_REPLY
            user_digits = _user_digit_sequences(conversation)
            if user_digits:
                allowed_digits = user_digits | _tool_digit_sequences(conversation)
                altered = _find_altered_digits(reply_text, allowed_digits)
                if altered:
                    if not fidelity_nudged and (round_index + 1) < rounds_limit:
                        fidelity_nudged = True
                        conversation.append({"role": "assistant", "content": reply_text or ""})
                        conversation.append(
                            {
                                "role": "system",
                                "content": (
                                    f"Input fidelity error: you altered number(s) {altered}. "
                                    f"Use the exact user-provided number(s) {sorted(user_digits)} verbatim."
                                ),
                            }
                        )
                        continue
                    reply_text = (
                        "I detected a number mismatch while drafting the response and stopped "
                        f"to preserve accuracy. Please confirm the exact number: {', '.join(sorted(user_digits))}."
                    )
            return {
                "reply": reply_text,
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

        round_progressed = False
        round_had_action = False

        for call in calls:
            if executed_total >= tool_budget:
                stopped_reason = f"tool call limit reached ({tool_budget} calls)"
                break
            if engine_task is not None:
                engine_task.step_begin(call["name"], call["arguments"])
            sig = _call_signature(call["name"], call["arguments"])
            is_inspect = call["name"] in _INSPECTION_TOOLS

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
            elif is_inspect and seen_inspections.get(sig) == state_epoch:
                message = (
                    f"duplicate {call['name']} call in this turn with unchanged screen/state; "
                    "use the previous result to choose a different step or reply concisely"
                )
                outcome = tools.ToolResult(
                    call["id"],
                    call["name"],
                    False,
                    json.dumps({"ok": False, "error": message, "duplicate": True}),
                    message,
                )
            elif seen_failed.get(sig) == state_epoch:
                message = (
                    f"{call['name']} with these exact arguments already failed in this state; "
                    "try an alternative route instead of repeating it"
                )
                outcome = tools.ToolResult(
                    call["id"],
                    call["name"],
                    False,
                    json.dumps({"ok": False, "error": message, "duplicate_failed": True}),
                    message,
                )
            elif not is_inspect and sig == last_action_sig and consecutive_same_action >= 2:
                message = (
                    f"repeated identical {call['name']} call blocked to prevent a loop; "
                    "inspect the screen or try a different action"
                )
                outcome = tools.ToolResult(
                    call["id"],
                    call["name"],
                    False,
                    json.dumps({"ok": False, "error": message, "loop_blocked": True}),
                    message,
                )
            else:
                user_digits = _user_digit_sequences(conversation)
                altered = _find_altered_digits(
                    call["arguments"], user_digits | _tool_digit_sequences(conversation)
                )
                if altered:
                    message = (
                        f"input fidelity check failed: {altered} does not match user-provided "
                        f"number(s) {sorted(user_digits)}; retry with the exact number"
                    )
                    outcome = tools.ToolResult(
                        call["id"],
                        call["name"],
                        False,
                        json.dumps({"ok": False, "error": message}),
                        message,
                    )
                else:
                    if engine_task is not None:
                        category = policy.classify(call["name"], arguments=call["arguments"])
                        if policy.requires_approval(category) and not settings.tools_auto_approve:
                            engine_task.approval_pre(call["name"], call["arguments"], category)
                    outcome = await ledger.run(call["id"], call["name"], call["arguments"])
                    executed_total += 1
                    if '"approval": "denied_or_timeout"' in outcome.content:
                        denied.add(call["name"])
                    elif outcome.ok:
                        round_progressed = True
                        if is_inspect:
                            seen_inspections[sig] = state_epoch
                        else:
                            state_epoch += 1
                            round_had_action = True
                            if sig == last_action_sig:
                                consecutive_same_action += 1
                            else:
                                last_action_sig = sig
                                consecutive_same_action = 1
                        if tools.REGISTRY.get(call["name"]) is not None and tools.REGISTRY[call["name"]].side_effecting:
                            side_effects += 1
                    else:
                        seen_failed[sig] = state_epoch
            conversation.append(
                {"role": "tool", "tool_call_id": outcome.call_id or call["id"], "content": outcome.content}
            )
            if engine_task is not None:
                engine_task.step_end(call["name"], ok=outcome.ok, detail=outcome.content[:200])

        if stopped_reason:
            break

        if round_had_action or (round_progressed and no_progress_rounds == 0 and round_index == 0):
            no_progress_rounds = 0
        else:
            no_progress_rounds += 1

        if no_progress_rounds >= 3:
            stopped_reason = "no progress after repeated or failing tool calls (limit reached)"
            break

        if no_progress_rounds == 2 and (round_index + 1) < rounds_limit:
            conversation.append(
                {
                    "role": "system",
                    "content": (
                        "No progress detected across recent rounds. Stop repeating inspection or "
                        "failed calls; either take a different concrete step or summarize what "
                        "succeeded and what blocked you."
                    ),
                }
            )
        elif not budget_warned and round_index == (rounds_limit - 2) and executed_total > 0:
            budget_warned = True
            conversation.append(
                {
                    "role": "system",
                    "content": (
                        "Tool budget is nearly exhausted (1 round remaining). Provide a concise "
                        "final response summarizing completed and verified results, or take at "
                        "most one final verification step."
                    ),
                }
            )

    if side_effects > 0:
        synthesised = await _synthesise_final_reply(
            conversation, executed_total, side_effects, min(rounds_limit, round_index + 1)
        )
        if synthesised is not None:
            return synthesised

    return {
        "reply": None,
        "error": stopped_reason or f"tool call limit reached after {rounds_limit} rounds",
        "tool_calls": executed_total,
        "side_effects": side_effects,
        "rounds": min(rounds_limit, round_index + 1) if "round_index" in locals() else 0,
    }
