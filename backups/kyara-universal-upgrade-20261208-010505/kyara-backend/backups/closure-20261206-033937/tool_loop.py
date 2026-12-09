from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import execution
import nvidia_router
import orchestrator
import policy
import task_checkpoint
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
    "pc_screen_vision",
    "pc_media_understand",
    "pc_browser_read",
    "pc_browser_tabs",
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


def _user_digit_sequences(
    messages: list[dict[str, Any]],
    extra_protected: list[str] | None = None,
) -> set[str]:
    digits: set[str] = set(extra_protected or ())
    for msg in messages:
        if isinstance(msg, dict) and msg.get("role") == "user":
            digits.update(task_checkpoint.extract_protected_numbers(str(msg.get("content") or "")))
    return digits


def _tool_digit_sequences(messages: list[dict[str, Any]]) -> set[str]:
    digits: set[str] = set()
    for msg in messages:
        if isinstance(msg, dict) and msg.get("role") == "tool":
            digits.update(task_checkpoint.extract_protected_numbers(str(msg.get("content") or "")))
    return digits


def _find_altered_digits(value: Any, allowed_digits: set[str]) -> list[str]:
    """Return any 6-15 digit sequence in ``value`` not present in ``allowed_digits``."""
    return task_checkpoint.find_mismatched_numbers(value, allowed_digits)


def _should_nudge_unverified_refusal(user_text: str, reply_text: str | None) -> bool:
    if not user_text or not reply_text:
        return False
    return bool(_ACTIONABLE_RE.search(user_text) and _REFUSAL_RE.search(reply_text))


_MANUAL_HANDOFF_RE = re.compile(
    r"\b(?:manually|you(?:'ll| will| can)? (?:need to|have to|finish|complete|click|save|press|enter)|"
    r"please (?:click|press|complete|finish|enter|save)|remaining (?:clicks|steps)|"
    r"khud (?:karna|click|save)|baaki (?:aap|khud)|karna padega|karna hoga)\b",
    re.IGNORECASE,
)
_INCOMPLETE_HANDOFF_NUDGE = (
    "Do NOT ask the user to perform remaining clicks or steps manually when you have "
    "computer-use tools available. Inspect the current screen/UI (pc_screen_vision, "
    "pc_screen_understand, or pc_win_inspect), check which steps already completed, "
    "avoid repeating completed side effects, and finish or verify the remaining steps yourself."
)


def _is_premature_manual_handoff(
    user_text: str,
    reply_text: str | None,
    denied_tools: set[str],
) -> bool:
    if not user_text or not reply_text or denied_tools:
        return False
    return bool(_ACTIONABLE_RE.search(user_text) and _MANUAL_HANDOFF_RE.search(reply_text))


_TOOL_ALIASES = {
    "whatsapp_send": "pc_whatsapp_send",
    "whatsapp_compose": "pc_whatsapp_compose",
    "whatsapp_draft": "pc_whatsapp_compose",
    "whatsapp_menu": "pc_whatsapp_menu",
    "whatsapp_open": "pc_whatsapp_open",
}




def _extract_one_text_call(parsed: Any, idx: int) -> dict[str, Any] | None:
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
        return None
    name = _TOOL_ALIASES.get(name.strip(), name.strip())
    if name not in tools.REGISTRY:
        return None
    parse_err = None
    if arguments is None:
        arguments = {}
    elif not isinstance(arguments, dict):
        parse_err = f"arguments for {name} must be an object"
        arguments = {}
    return {
        "id": f"text_{idx}_{name}" if idx else f"text_{name}",
        "name": name,
        "arguments": arguments,
        "parse_error": parse_err,
    }


def _text_calls(text: str | None) -> list[dict[str, Any]]:
    """Recover single or multiple newline-separated JSON tool calls emitted as plain text."""
    if not text:
        return []
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```[a-zA-Z0-9]*\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped).strip()
    if not stripped or stripped[0] not in "{[":
        return []

    objs: list[Any] = []
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, list) and parsed and not (len(parsed) == 2 and isinstance(parsed[0], str)):
            objs.extend(parsed)
        else:
            objs.append(parsed)
    except Exception:
        decoder = json.JSONDecoder()
        pos = 0
        length = len(stripped)
        while pos < length:
            while pos < length and stripped[pos].isspace():
                pos += 1
            if pos >= length:
                break
            try:
                obj, next_pos = decoder.raw_decode(stripped, pos)
                objs.append(obj)
                pos = next_pos
            except Exception:
                return []

    calls: list[dict[str, Any]] = []
    for idx, obj in enumerate(objs):
        call = _extract_one_text_call(obj, idx)
        if call is None:
            return []
        calls.append(call)
    return calls


def _looks_like_tool_json(text: str | None) -> bool:
    """True when a reply is raw JSON tool call(s) (single or multi-line), not prose."""
    if not text:
        return False
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```[a-zA-Z0-9]*\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped).strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            if isinstance(json.loads(stripped), dict):
                return True
        except Exception:
            pass
    if _text_calls(text):
        return True
    for line in stripped.splitlines():
        ln = line.strip()
        if ln.startswith("{") and ln.endswith("}") and ('"tool"' in ln or '"arguments"' in ln or '"name"' in ln):
            return True
    return False


_EXPLICIT_APP_RE = re.compile(
    r"\b(notepad|calculator|calc|chrome|edge|browser|explorer|settings|word|excel|terminal|powershell|cmd)\b",
    re.IGNORECASE,
)


def _isolate_task_context(messages: list[dict[str, Any]], user_text: str) -> list[dict[str, Any]]:
    """Drop unrelated earlier WhatsApp turns when the user explicitly targets another app."""
    low = (user_text or "").lower()
    if not low or re.search(r"\b(?:whatsapp|wa)\b", low):
        return list(messages)
    app_match = _EXPLICIT_APP_RE.search(low)
    if not app_match:
        return list(messages)
    target_app = app_match.group(1)
    # Find index of the latest user message
    last_user_idx = -1
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], dict) and messages[i].get("role") == "user":
            last_user_idx = i
            break
    filtered: list[dict[str, Any]] = []
    dropped = False
    for idx, msg in enumerate(messages):
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role == "system" or idx == last_user_idx:
            filtered.append(msg)
            continue
        content = str(msg.get("content") or "").lower()
        tcalls = str(msg.get("tool_calls") or "").lower()
        if "whatsapp" in content or "pc_whatsapp_" in content or "pc_whatsapp_" in tcalls:
            dropped = True
            continue
        filtered.append(msg)
    if dropped:
        filtered.append(
            {
                "role": "system",
                "content": (
                    f"Task focus: the current request explicitly targets '{target_app}'. "
                    "Earlier unrelated WhatsApp turns were excluded; use tools appropriate for "
                    f"'{target_app}'."
                ),
            }
        )
    return filtered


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
    session: str | None = None,
    checkpoint_path: Path | None = None,
    resume: bool = False,
) -> dict[str, Any]:
    """Drive the model -> tool -> model loop with adaptive budgets, checkpoints and failover-safe execution."""
    ledger = state or tools.ExecutionState()
    started_at = time.monotonic()
    user_text = _latest_user_text(messages)
    conversation = _isolate_task_context(messages, user_text)

    resumed_cp: dict[str, Any] | None = None
    if resume and session:
        cand = task_checkpoint.load_checkpoint(session, path=checkpoint_path)
        if task_checkpoint.is_resumable(cand):
            resumed_cp = cand

    if max_rounds is not None:
        fixed = max(1, int(max_rounds))
        budget: dict[str, Any] = {
            "complexity": "custom",
            "initial_rounds": fixed,
            "current_budget": fixed,
            "hard_rounds": fixed,
            "tool_budget": max(MAX_TOOL_CALLS_PER_TURN, fixed * 2),
            "time_budget_s": 300,
            "max_windows": 1,
            "window_index": 1,
        }
    else:
        budget = task_checkpoint.classify_complexity(user_text, conversation, is_resumed=bool(resumed_cp))

    task_id = (resumed_cp or {}).get("task_id") or (getattr(engine_task, "id", "") if engine_task else "") or task_checkpoint.new_task_id()
    protected_numbers: list[str] = list((resumed_cp or {}).get("protected_values", {}).get("numbers") or [])
    for num in task_checkpoint.extract_protected_numbers(user_text):
        if num not in protected_numbers:
            protected_numbers.append(num)
    protected_names: list[str] = list((resumed_cp or {}).get("protected_values", {}).get("names") or [])
    for cname in task_checkpoint.extract_protected_names(user_text):
        if cname not in protected_names:
            protected_names.append(cname)

    completed_side_effects: set[str] = set((resumed_cp or {}).get("completed_side_effect_sigs") or [])
    completed_steps: list[str] = list((resumed_cp or {}).get("completed_steps") or [])
    verified_outcomes: list[str] = list((resumed_cp or {}).get("verified_outcomes") or [])
    unverified_outcomes: list[str] = list((resumed_cp or {}).get("unverified_outcomes") or [])
    failures: list[dict[str, Any]] = list((resumed_cp or {}).get("failures") or [])
    uncertain_actions: list[dict[str, Any]] = list((resumed_cp or {}).get("uncertain_actions") or [])
    tool_history: list[dict[str, Any]] = list((resumed_cp or {}).get("tool_history") or [])
    screen_context = str((resumed_cp or {}).get("screen_context") or "")
    denied: set[str] = set((resumed_cp or {}).get("approval_state", {}).get("denied") or [])

    if resumed_cp is not None:
        prev_window = int((resumed_cp.get("budget") or {}).get("window_index") or 1)
        budget["window_index"] = prev_window + 1
        was_human_verif = resumed_cp.get("status") == "awaiting_human_verification"
        orig_req = str(resumed_cp.get("user_request") or "").strip()
        if orig_req and user_text.strip().lower() in {"resume", "continue", "carry on", "chalu", "wapas shuru", "wapas chalu"}:
            user_text = orig_req
            for idx in range(len(conversation) - 1, -1, -1):
                if isinstance(conversation[idx], dict) and conversation[idx].get("role") == "user":
                    conversation[idx] = {**conversation[idx], "content": orig_req}
                    break
        extra_resume = (
            " Human verification/CAPTCHA was completed by the user: call pc_browser_read ONCE to confirm the cleared page, "
            "and if security_challenge is absent, answer the original request directly without repeating pc_browser_read."
            if was_human_verif
            else " Do NOT repeat already completed side-effecting actions; reinspect the current UI before acting if the screen may have changed."
        )
        resume_note = (
            f"Resuming checkpointed task (id={task_id}, window={budget['window_index']}/{budget['max_windows']}). "
            f"Original request: {orig_req or user_text}. "
            f"Completed steps: {completed_steps or ['none']}. "
            f"Protected numbers: {protected_numbers or ['none']}. "
            f"Last screen context: {screen_context or 'unknown'}."
            + extra_resume
        )
        conversation.append({"role": "system", "content": resume_note})
        if engine_task is not None and hasattr(engine_task, "set_phase"):
            engine_task.set_phase("resuming", resuming=True)

    executed_total = 0
    side_effects = 0
    provider_errors = 0
    refusal_nudged = False
    handoff_nudged = False
    fidelity_nudged = False

    if settings.tools_enabled and user_text and resumed_cp is None:
        cap_plan = orchestrator.select_capabilities(user_text, conversation, screen_context)
        learned_hint = ""
        try:
            import learning as _learning
            hit = await _learning.store.match(user_text)
            rule = hit.get("rule") if isinstance(hit, dict) else None
            if isinstance(rule, dict) and rule.get("correct") and rule.get("confirmed", True):
                learned_hint = f" Learned rule (advisory; never overrides L1-L5): {rule['correct']}."
        except Exception:
            learned_hint = ""
        conversation.append(
            {
                "role": "system",
                "content": (
                    f"Capability plan: apps={cap_plan['apps']}, "
                    f"capabilities={cap_plan['capabilities']}, "
                    f"strategy={cap_plan['strategy']}, "
                    f"verify={cap_plan['verification']}.{learned_hint} "
                    "Use UIA, vision (pc_screen_vision), mouse, keyboard, browser, files, or terminal "
                    "in combination as needed; never give up with manual instructions when tools can finish."
                ),
            }
        )
    budget_warned = False
    state_epoch = 0
    seen_inspections: dict[str, int] = {}
    seen_failed: dict[str, int] = {}
    last_action_sig = ""
    consecutive_same_action = 0
    no_progress_rounds = 0
    stopped_reason = ""
    round_index = 0
    awaiting_recovery_inspect = bool(uncertain_actions)
    model_ms_total = 0
    tool_ms_total = 0

    def _snap_budget() -> dict[str, Any]:
        snap = task_checkpoint.budget_view(
            budget,
            rounds_used=round_index,
            tool_calls=executed_total,
            started_monotonic=started_at,
            provider_errors=provider_errors,
        )
        if engine_task is not None and hasattr(engine_task, "set_budget"):
            engine_task.set_budget(snap)
        return snap

    def _save_cp(status: str, pending_note: str = "") -> dict[str, Any] | None:
        if not session:
            return None
        return task_checkpoint.save_checkpoint(
            session,
            {
                "task_id": task_id,
                "user_request": (resumed_cp or {}).get("user_request") or user_text,
                "objective": (resumed_cp or {}).get("objective") or user_text[:200],
                "status": status,
                "phase": getattr(engine_task, "phase", status) if engine_task else status,
                "completed_steps": completed_steps[-30:],
                "pending_steps": [pending_note] if pending_note else [],
                "verified_outcomes": verified_outcomes[-20:],
                "unverified_outcomes": unverified_outcomes[-20:],
                "screen_context": screen_context[:400],
                "tool_history": execution.redact(tool_history[-30:]),
                "failures": execution.redact(failures[-20:]),
                "uncertain_actions": execution.redact(uncertain_actions[-20:]),
                "completed_side_effect_sigs": sorted(completed_side_effects),
                "approval_state": {"denied": sorted(denied)},
                "protected_values": {"numbers": protected_numbers, "names": protected_names},
                "budget": _snap_budget(),
            },
            path=checkpoint_path,
        )

    _snap_budget()

    while round_index < int(budget["current_budget"]):
        if (time.monotonic() - started_at) >= float(budget["time_budget_s"]):
            stopped_reason = f"time budget reached ({budget['time_budget_s']}s)"
            break
        if engine_task is not None:
            await engine_task.gate()
            if hasattr(engine_task, "set_phase"):
                engine_task.set_phase("planning", resuming=bool(resumed_cp and round_index == 0))
        _snap_budget()

        _t_model = time.monotonic()
        result = await orchestrator.orchestrator.complete(
            conversation,
            tools=tools.specs() if settings.tools_enabled else None,
            tool_choice="auto" if settings.tools_enabled else None,
            max_tokens=1024,
        )
        model_ms_total += int((time.monotonic() - _t_model) * 1000)
        if result["error"]:
            provider_errors += 1
            if session and (executed_total > 0 or resumed_cp is not None):
                _save_cp("provider_blocked", f"provider unavailable: {result['error']}")
            return {
                "reply": None,
                "error": result["error"],
                "provider_error": True,
                "tool_calls": executed_total,
                "side_effects": side_effects,
                "rounds": round_index + 1,
                "budget": _snap_budget(),
                "task_id": task_id,
            }

        calls = _normalise_calls(result.get("tool_calls"))
        if not calls:
            recovered = _text_calls(result["reply"])
            if recovered:
                calls = recovered
        if not calls:
            if result.get("finish_reason") == "length":
                return {
                    "reply": None,
                    "error": "content too long for the tool path; falling back to streaming",
                    "tool_calls": executed_total,
                    "side_effects": side_effects,
                    "rounds": round_index + 1,
                    "budget": _snap_budget(),
                }
            reply_text = result["reply"]
            if _looks_like_tool_json(reply_text):
                return {
                    "reply": None,
                    "error": "the assistant could not complete this request cleanly; please try again",
                    "tool_calls": executed_total,
                    "side_effects": side_effects,
                    "rounds": round_index + 1,
                    "budget": _snap_budget(),
                }
            leak = nvidia_router.reply_leak_category(reply_text)
            if leak:
                return {
                    "reply": None,
                    "error": "the assistant could not complete this request cleanly; please try again",
                    "tool_calls": executed_total,
                    "side_effects": side_effects,
                    "rounds": round_index + 1,
                    "leak": leak,
                    "budget": _snap_budget(),
                }
            if (
                settings.tools_enabled
                and executed_total == 0
                and _should_nudge_unverified_refusal(_latest_user_text(conversation), reply_text)
            ):
                if not refusal_nudged and (round_index + 1) < int(budget["current_budget"]):
                    refusal_nudged = True
                    conversation.append({"role": "assistant", "content": reply_text or ""})
                    conversation.append({"role": "system", "content": _COMPUTER_USE_NUDGE})
                    round_index += 1
                    continue
                reply_text = _UNVERIFIED_BLOCKER_REPLY
            elif (
                settings.tools_enabled
                and executed_total > 0
                and _is_premature_manual_handoff(_latest_user_text(conversation), reply_text, denied)
                and not handoff_nudged
                and (round_index + 1) < int(budget["current_budget"])
            ):
                handoff_nudged = True
                conversation.append({"role": "assistant", "content": reply_text or ""})
                conversation.append({"role": "system", "content": _INCOMPLETE_HANDOFF_NUDGE})
                round_index += 1
                continue
            user_digits = _user_digit_sequences(conversation, protected_numbers)
            if user_digits:
                allowed_digits = user_digits | _tool_digit_sequences(conversation)
                altered = _find_altered_digits(reply_text, allowed_digits)
                if altered:
                    if not fidelity_nudged and (round_index + 1) < int(budget["current_budget"]):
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
                        round_index += 1
                        continue
                    reply_text = (
                        "I detected a number mismatch while drafting the response and stopped "
                        f"to preserve accuracy. Please confirm the exact number: {', '.join(sorted(user_digits))}."
                    )
            if session:
                task_checkpoint.clear_checkpoint(session, path=checkpoint_path)
            round_index += 1
            return {
                "reply": reply_text,
                "error": None,
                "tool_calls": executed_total,
                "side_effects": side_effects,
                "rounds": round_index,
                "budget": _snap_budget(),
                "task_id": task_id,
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
        round_recovery_inspected = False

        for call in calls:
            if executed_total >= int(budget["tool_budget"]):
                stopped_reason = f"tool call limit reached ({budget['tool_budget']} calls)"
                break
            if engine_task is not None:
                engine_task.step_begin(call["name"], call["arguments"])
                if hasattr(engine_task, "set_phase"):
                    engine_task.set_phase("observing" if call["name"] in _INSPECTION_TOOLS else "acting")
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
            elif sig in completed_side_effects:
                message = (
                    f"{call['name']} with these exact arguments already completed before resume; "
                    "not repeating completed side effect"
                )
                outcome = tools.ToolResult(
                    call["id"],
                    call["name"],
                    True,
                    json.dumps({"ok": True, "already_completed": True, "message": message}),
                    message,
                )
                round_progressed = True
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
            elif not is_inspect and awaiting_recovery_inspect:
                message = (
                    f"{call['name']} blocked until screen state is inspected after the previous uncertain/timed-out "
                    "action; call pc_screen_vision, pc_screen_understand, or pc_win_inspect first"
                )
                outcome = tools.ToolResult(
                    call["id"],
                    call["name"],
                    False,
                    json.dumps({"ok": False, "error": message, "recovery_inspect_required": True}),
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
                user_digits = _user_digit_sequences(conversation, protected_numbers)
                altered = _find_altered_digits(
                    call["arguments"], user_digits | _tool_digit_sequences(conversation)
                )
                name_mismatch = ""
                if call["name"] == "pc_whatsapp_save_contact" and protected_names:
                    arg_name = str(call["arguments"].get("name") or "").strip()
                    if arg_name and arg_name not in protected_names:
                        name_mismatch = f"name {arg_name!r} does not match user-provided {protected_names}"
                if altered or name_mismatch:
                    message = name_mismatch or (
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
                    _t_tool = time.monotonic()
                    outcome = await ledger.run(call["id"], call["name"], call["arguments"])
                    tool_ms_total += int((time.monotonic() - _t_tool) * 1000)
                    executed_total += 1
                    step_summary = str(getattr(outcome, "summary_text", "") or outcome.content or "")[:160]
                    tool_history.append({"tool": call["name"], "ok": outcome.ok, "summary": step_summary})
                    if '"approval": "denied_or_timeout"' in outcome.content:
                        denied.add(call["name"])
                        failures.append({"tool": call["name"], "error": "approval denied or timed out"})
                    elif outcome.ok:
                        round_progressed = True
                        completed_steps.append(f"{call['name']}: {step_summary[:120] or 'ok'}")
                        if is_inspect:
                            seen_inspections[sig] = state_epoch
                            if awaiting_recovery_inspect or (resumed_cp and resumed_cp.get("status") == "awaiting_human_verification"):
                                awaiting_recovery_inspect = False
                                round_recovery_inspected = True
                            if call["name"] in {"pc_screen_understand", "pc_screen_vision", "pc_win_inspect", "pc_win_read"}:
                                screen_context = step_summary[:300] or outcome.content[:300]
                        else:
                            state_epoch += 1
                            round_had_action = True
                            if sig == last_action_sig:
                                consecutive_same_action += 1
                            else:
                                last_action_sig = sig
                                consecutive_same_action = 1
                        if '"verified": true' in outcome.content.lower():
                            verified_outcomes.append(f"{call['name']}: {step_summary[:120]}")
                        elif not is_inspect:
                            unverified_outcomes.append(f"{call['name']}: {step_summary[:120]}")
                        if tools.REGISTRY.get(call["name"]) is not None and tools.REGISTRY[call["name"]].side_effecting:
                            side_effects += 1
                            completed_side_effects.add(sig)
                        if '"security_challenge": true' in outcome.content.lower():
                            if session:
                                _save_cp("awaiting_human_verification", "human verification / CAPTCHA required in browser")
                            if engine_task is not None and hasattr(engine_task, "set_phase"):
                                engine_task.set_phase("awaiting_human_verification")
                            return {
                                "reply": (
                                    "Human verification (CAPTCHA / security check) is required in the open browser window. "
                                    "Please complete it manually, then say 'resume' or 'continue' and I will pick up from this checkpoint."
                                ),
                                "error": None,
                                "awaiting_human_verification": True,
                                "tool_calls": executed_total,
                                "side_effects": side_effects,
                                "rounds": round_index + 1,
                                "budget": _snap_budget(),
                                "task_id": task_id,
                                "checkpointed": bool(session),
                            }
                    else:
                        seen_failed[sig] = state_epoch
                        failures.append({"tool": call["name"], "error": step_summary})
                        if '"status": "uncertain"' in outcome.content or "timed out" in step_summary.lower():
                            uncertain_actions.append({"tool": call["name"], "sig": sig, "error": step_summary})
                            awaiting_recovery_inspect = True
                            if session:
                                _save_cp("uncertain_recovery", f"{call['name']} timed out or uncertain")
                            conversation.append(
                                {
                                    "role": "system",
                                    "content": (
                                        f"Recovery required: {call['name']} timed out or returned an uncertain status. "
                                        "Do NOT blindly repeat the failed/uncertain tool. Inspect the current screen/UI state "
                                        "first (pc_screen_vision, pc_screen_understand, or pc_win_inspect) to see what already "
                                        "happened, choose the best available capability, and complete the remaining steps."
                                    ),
                                }
                            )
                        elif any(k in step_summary.lower() for k in ("not found", "no window", "stale", "outside")):
                            conversation.append(
                                {
                                    "role": "system",
                                    "content": (
                                        f"Self-diagnosis: {call['name']} failed ({step_summary[:100]}). "
                                        "Choose an alternative capability (e.g. pc_open_app/pc_win_list if window is missing, "
                                        "or pc_screen_vision/pc_mouse/pc_win_keys if a UIA control is missing)."
                                    ),
                                }
                            )
            conversation.append(
                {"role": "tool", "tool_call_id": outcome.call_id or call["id"], "content": outcome.content}
            )
            if engine_task is not None:
                engine_task.step_end(call["name"], ok=outcome.ok, detail=outcome.content[:200])

        round_index += 1
        _snap_budget()

        if stopped_reason:
            break

        if round_had_action or round_recovery_inspected or (round_progressed and no_progress_rounds == 0 and round_index == 1):
            no_progress_rounds = 0
        else:
            no_progress_rounds += 1

        if no_progress_rounds >= 3:
            stopped_reason = "no progress after repeated or failing tool calls (limit reached)"
            break

        # Adaptive budget extension only when measurable progress is occurring
        if round_had_action and (int(budget["current_budget"]) - round_index) <= 2:
            task_checkpoint.can_extend_budget(budget, rounds_used=round_index, has_progress=True)
            _snap_budget()

        if no_progress_rounds == 2 and round_index < int(budget["current_budget"]):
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
        elif not budget_warned and round_index == (int(budget["current_budget"]) - 1) and executed_total > 0:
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

    checkpoint_record: dict[str, Any] | None = None
    if session and (executed_total > 0 or resumed_cp is not None):
        checkpoint_record = _save_cp("checkpointed", stopped_reason or "budget window ended")
        if engine_task is not None and hasattr(engine_task, "set_phase"):
            engine_task.set_phase("checkpointed")

    if side_effects > 0:
        if engine_task is not None and hasattr(engine_task, "set_phase"):
            engine_task.set_phase("synthesising")
        synthesised = await _synthesise_final_reply(
            conversation, executed_total, side_effects, round_index
        )
        if synthesised is not None:
            synthesised["budget"] = _snap_budget()
            synthesised["task_id"] = task_id
            if checkpoint_record is not None:
                synthesised["checkpointed"] = True
            return synthesised

    return {
        "reply": None,
        "error": stopped_reason or f"tool call limit reached after {budget['current_budget']} rounds",
        "tool_calls": executed_total,
        "side_effects": side_effects,
        "rounds": round_index,
        "budget": _snap_budget(),
        "task_id": task_id,
        "checkpointed": checkpoint_record is not None,
    }
