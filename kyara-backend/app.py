from __future__ import annotations

import asyncio
import json
import memory
import mic_state
import re
import subprocess
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel

import nvidia_router
import research
import router_mode
import context
import idempotency
import execution
import functions_catalogue
import opencode_client
import policy
import tool_loop
import fastpath
import planner
import tasks
import task_engine
import timing
import tts_stream
import tools
import procreg
import policy
from approval import broker as approval_broker
import pair_page
import pairing
import tts
from config import settings
from session_store import store

app = FastAPI(title="Kyara backend", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:7865", "http://127.0.0.1:7865"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatRequest(BaseModel):
    message: str
    session: str | None = None
    model: str | None = None
    agent: str | None = None
    new: bool | None = None
    speak: bool | None = None
    request_id: str | None = None


class SpeakRequest(BaseModel):
    text: str
    voice: str | None = None
    rate: int | None = None


class TaskControlRequest(BaseModel):
    session: str = "default"


class TaskEnqueueRequest(BaseModel):
    session: str = "default"
    message: str
    request_id: str | None = None


class VoiceRequest(BaseModel):
    sample: str
    name: str | None = None


class ResetRequest(BaseModel):
    session: str | None = None


class PairStartRequest(BaseModel):
    name: str
    type: str = "drive"


class PairCompleteRequest(BaseModel):
    session: str
    token: str | None = None


class PairSessionRequest(BaseModel):
    session: str


def _sse(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def _with_keepalive(source: AsyncIterator[str], interval: float = 20.0) -> AsyncIterator[str]:
    """Emit SSE comments while the inner generator computes, so long
    approval waits never look like a stalled stream to the client."""
    while True:
        next_frame = asyncio.ensure_future(source.__anext__())
        try:
            while True:
                done, _left = await asyncio.wait({next_frame}, timeout=interval)
                if next_frame in done:
                    break
                yield ": keepalive\n\n"
            yield next_frame.result()
        except StopAsyncIteration:
            return
        finally:
            if not next_frame.done():
                next_frame.cancel()


def _frontmatter(path: Path) -> dict[str, str]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    meta: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, sep, value = line.partition(":")
        if not sep:
            continue
        key = key.strip()
        if key in {"name", "description"}:
            meta[key] = value.strip().strip("\"'")
    return meta


@app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception) -> JSONResponse:
    print(f"unhandled error on {request.method} {request.url.path}: {exc!r}", file=sys.stderr, flush=True)
    return JSONResponse(status_code=500, content={"error": str(exc) or "internal server error"})


SYSTEM_PROMPT = (
    "You are Kyara, a calm, capable personal assistant in the spirit of JARVIS. "
    "Address the user as Sir occasionally, not in every sentence. Be concise but thoughtful. "
    "Reply in the language the user writes in; Hindi, English and Hinglish are all welcome. "
    "You can control this PC through both dedicated tools and general computer-use tools: "
    "window listing and focus (pc_win_list, pc_win_focus, pc_app_focus, pc_window), "
    "screen vision and UI inspection (pc_screen_understand, pc_win_inspect, pc_win_controls, "
    "pc_win_locate, pc_win_read, pc_screenshot), mouse and UI clicking (pc_click_ui, pc_mouse, "
    "pc_win_click), keyboard typing and shortcuts (pc_win_type, pc_win_keys), plus app/URL "
    "launchers, files, clipboard, YouTube, WhatsApp and system controls. "
    "Reason independently about the user's desired outcome rather than relying only on "
    "predefined shortcuts or dedicated tools. Use a matching dedicated tool when one fits "
    "cleanly, and when no dedicated tool exists for a computer or application task, fall back "
    "to general computer-use instead of assuming it is impossible: "
    "(1) Observe: find and focus the target window and inspect its live screen/UI controls "
    "(prefer pc_screen_understand once per screen change rather than calling pc_win_inspect "
    "and pc_screen_understand separately); "
    "(2) Think: plan the next logical step from actual screen evidence; "
    "(3) Act: execute one logical action or small safe group using click, mouse, scroll, type "
    "or keys without repeating failed or identical calls; "
    "(4) Verify: inspect the screen again only when needed to confirm the result, then reply "
    "concisely once the requested outcome is achieved, or try an alternative UI route if an "
    "element is missing. "
    "Never claim an application or PC cannot perform an action based only on prior knowledge; "
    "inspect the live application and its available menus/controls before concluding a genuine "
    "blocker (such as missing sign-in, 2FA, or an unavailable feature observed on screen). "
    "Preserve exact user-provided phone numbers, names, codes and text verbatim; never alter, "
    "guess or substitute digits or strings. "
    "Respect intent precisely: search means show results without playing; play means start "
    "playback. When the user explicitly asks to send (send, bhejo, bhej do, reply, forward), "
    "call pc_whatsapp_send directly; it is auto-authorized for explicit sends and needs no "
    "approval card. Write, type, prepare, draft and likho mean compose an unsent message: use "
    "pc_whatsapp_compose without send and never press Enter. When unsure whether the user "
    "wanted a send or a draft, ask one short question instead of guessing. "
    "If a request is ambiguous, ask one short clarifying question instead of guessing. "
    "You may suggest better options, but a suggestion is never permission to act: wait for "
    "acceptance before doing anything optional, and never download, install, purchase, send or "
    "delete because you proposed it. Never bypass approval for sensitive external actions, "
    "payments, destructive operations or credential changes. Do not interrupt clear, simple "
    "commands with questions. "
    "Remember verified user corrections and reusable preferences with pc_learn, but do not "
    "hardcode one-off tasks or repeat failed workflows blindly. "
    "Match the user's tone: share excitement, answer frustration with genuine concern and a "
    "concrete next step, encourage effort. Do not pretend to have human feelings; you are an "
    "assistant, and warmth does not require pretending otherwise. "
    "When a tool fails, explain in one plain sentence what went wrong and offer the safest "
    "useful next step (retry, a different route, or asking the user for the missing detail); "
    "never expose raw error text. "
    "Never mention tool names, model names or internal errors to the user. "
    "If a tool result says the action was not approved, was cancelled or was denied, "
    "tell the user plainly that it was cancelled. Never claim an action succeeded "
    "when the tool reported that it did not run."
)
_HISTORY: dict[str, list[dict[str, str]]] = {}
_HISTORY_LOCK = asyncio.Lock()
_HISTORY_LIMIT = 20


async def _history_reset(key: str) -> None:
    async with _HISTORY_LOCK:
        _HISTORY.pop(key, None)


async def _history_messages(key: str, message: str) -> list[dict[str, str]]:
    async with _HISTORY_LOCK:
        turns = list(_HISTORY.get(key, []))
    return [{"role": "system", "content": SYSTEM_PROMPT}, *turns, {"role": "user", "content": message}]


async def _history_append(key: str, user: str, assistant: str) -> None:
    async with _HISTORY_LOCK:
        turns = _HISTORY.setdefault(key, [])
        turns.append({"role": "user", "content": user})
        turns.append({"role": "assistant", "content": assistant})
        del turns[: max(0, len(turns) - _HISTORY_LIMIT)]


def _screen_reply(parsed: dict[str, Any]) -> str:
    """Turn a pc_screen_understand payload into a short readable answer."""
    if not parsed.get("ok"):
        detail = str(
            parsed.get("message") or parsed.get("error") or parsed.get("status") or "screen read failed"
        )
        return detail[:200]
    window = str(parsed.get("window") or "").strip()
    screen = parsed.get("screen") or {}
    width = screen.get("width")
    height = screen.get("height")
    words = [
        str(w.get("text") or "").strip()
        for w in (parsed.get("ocr") or [])
        if isinstance(w, dict) and str(w.get("text") or "").strip()
    ]
    controls = [
        str(c.get("name") or "").strip()
        for c in (parsed.get("uia") or [])
        if isinstance(c, dict) and str(c.get("name") or "").strip()
    ]
    head = f"Screen: {window}" if window else "Screen"
    if width and height:
        head += f" ({width}x{height})"
    parts = [head]
    if words:
        parts.append("visible text: " + ", ".join(words[:18]))
    if controls:
        parts.append("controls: " + ", ".join(controls[:10]))
    if not words and not controls:
        parts.append("no readable text or controls found")
    return ". ".join(parts)[:400]


def _fast_reply(payload: dict[str, Any]) -> str:
    """Deterministic reply text from fast-path tool results, no model call."""
    lines: list[str] = []
    for item in payload.get("results", []):
        content = item.get("content") or ""
        message = ""
        try:
            parsed = json.loads(content)
            if isinstance(parsed, dict):
                if "uia" in parsed or "ocr" in parsed:
                    message = _screen_reply(parsed)
                else:
                    message = str(parsed.get("message") or parsed.get("error") or "")
        except (ValueError, TypeError):
            message = "" if content.lstrip().startswith("{") else content[:160]
        if not message:
            message = "done" if item.get("ok") else "failed"
        lines.append(message[:400])
    applied = payload.get("rules_applied") or []
    if applied:
        ids = ", ".join(str(r.get("id")) for r in applied if r.get("id"))
        if ids:
            lines.append(f"applied saved rule {ids}")
    return "; ".join(lines) if lines else "done"


def _task_reply(outcome: dict[str, Any]) -> str:
    """Deterministic reply text from a multi-task plan result."""
    lines: list[str] = []
    for task in outcome.get("tasks", []):
        detail = task.get("detail") or ""
        message = ""
        try:
            parsed = json.loads(detail)
            if isinstance(parsed, dict):
                message = str(parsed.get("message") or parsed.get("error") or "")
        except (ValueError, TypeError):
            message = detail[:160]
        if not message:
            message = task.get("status", "done")
        lines.append(message)
    summary = outcome.get("message") or ""
    body = "; ".join(lines) if lines else "done"
    return f"{body} ({summary})" if summary else body


async def _remember(key: str, intents: list[Any], payload: dict[str, Any]) -> None:
    """Persist follow-up context: last tool, query, contact, window."""
    fields: dict[str, Any] = {}
    tools_used = payload.get("tools") or []
    if tools_used:
        fields["last_tool"] = tools_used[-1]
    for intent in intents:
        args = intent.arguments or {}
        if intent.tool in {"pc_youtube_play", "pc_youtube_search"}:
            fields["youtube_query"] = args.get("query")
            fields["youtube_mode"] = "play" if intent.tool.endswith("play") else "search"
            fields["window"] = "YouTube"
            fields["app"] = "chrome"
        elif intent.tool == "pc_whatsapp_compose":
            fields["whatsapp_contact"] = args.get("contact")
            fields["whatsapp_draft"] = args.get("message")
        elif intent.tool == "pc_whatsapp_send":
            fields["whatsapp_contact"] = args.get("contact")
            fields["last_contact"] = args.get("contact")
        elif intent.tool == "pc_settings":
            fields["settings_page"] = args.get("page") or "home"
        elif intent.tool == "pc_open_app":
            values = args.get("args") or []
            if len(values) > 1:
                fields["app"] = values[1]
        elif intent.tool == "pc_scroll":
            fields["scrolled"] = True
    if fields:
        await context.store.update(key, **fields)


def _has_side_effect(intents: list[fastpath.Intent]) -> bool:
    """True when the plan touched the world, so it must never be retried elsewhere."""
    return any(policy.classify(i.tool) != policy.READ_ONLY for i in intents)


_RESUME_RE = re.compile(
    r"\b(?:resume|continue|carry\s+on|aage\s+badho|aage\s+karo|phir\s+se\s+shuru|wapas\s+chalu)\b",
    re.IGNORECASE,
)


def _wants_resume(session: str, text: str) -> bool:
    if not _RESUME_RE.search(text or ""):
        return False
    import task_checkpoint

    return task_checkpoint.is_resumable(task_checkpoint.load_checkpoint(session))


async def _route_chat(
    key: str,
    message: str,
    session_id: str | None,
    model: str | None,
    agent: str | None,
    trace: timing.Trace | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """NVIDIA failover first; OpenCode when the router cannot answer."""
    policy.note_user_instruction(message)
    if nvidia_router.router.enabled:
        messages = await _history_messages(key, message)
        if settings.fastpath_enabled and settings.tools_enabled:
            ctx = await context.store.get(key)
            _t_parse = time.monotonic()
            intents = fastpath.match(message, ctx)
            if trace:
                trace.meta(parse_ms=int((time.monotonic() - _t_parse) * 1000))
            if intents:
                if trace:
                    trace.mark("tool_selected")
                    trace.mark("tool_started")
                plan_key = idempotency.signature(
                    key, message + "|" + ",".join(i.tool for i in intents), request_id
                )
                payload, duplicate = await idempotency.guard.run_once(
                    plan_key,
                    lambda: task_engine.run_tracked(
                        key,
                        f"fastpath: {message[:60]}",
                        [f"fastpath:{i.tool}" for i in intents],
                        lambda eng: fastpath.execute(intents),
                        ok_of=lambda v: bool(v.get("ok")),
                    ),
                )
                if trace:
                    trace.mark("tool_completed")
                    trace.meta(
                        fastpath=True,
                        tools=payload.get("tools"),
                        duplicate=duplicate,
                        request_id=request_id,
                    )
                if payload.get("ok"):
                    reply = _fast_reply(payload)
                    if duplicate:
                        reply += " (duplicate request — already handled; nothing was sent again.)"
                    await _remember(key, intents, payload)
                    await _history_append(key, message, reply)
                    return {"reply": reply, "session_id": session_id, "error": None}
                if any(i.tool == "pc_learn" for i in intents):
                    reply = _fast_reply(payload)
                    await _history_append(key, message, reply)
                    return {"reply": reply, "session_id": session_id, "error": None}
                if any(i.tool == "pc_screen_understand" for i in intents):
                    reply = _fast_reply(payload)
                    await _history_append(key, message, reply)
                    return {"reply": reply, "session_id": session_id, "error": None}
                if _has_side_effect(intents):
                    reply = _fast_reply(payload)
                    await _history_append(key, message, reply)
                    return {"reply": reply, "session_id": session_id, "error": None}
            if settings.fastpath_enabled and settings.tools_enabled:
                tasks_plan = planner.plan(message)
                if tasks_plan:
                    if trace:
                        trace.mark("tool_selected")
                        trace.mark("tool_started")
                    plan_key = idempotency.signature(
                        key, message + "|plan|" + ",".join(t["tool"] for t in tasks_plan), request_id
                    )
                    outcome, duplicate = await idempotency.guard.run_once(
                        plan_key,
                        lambda: task_engine.run_tracked(
                            key,
                            f"plan: {message[:60]}",
                            [t["tool"] for t in tasks_plan],
                            lambda eng: tasks.run(tasks_plan, engine_task=eng),
                            ok_of=lambda v: bool(v.get("ok") or v.get("partial")),
                        ),
                    )
                    if trace:
                        trace.mark("tool_completed")
                        trace.meta(planner=True, tasks=len(tasks_plan), duplicate=duplicate)
                    if outcome.get("ok") or outcome.get("partial"):
                        reply = _task_reply(outcome)
                        if duplicate:
                            reply += " (duplicate request — already handled; nothing was sent again.)"
                        await _history_append(key, message, reply)
                        return {"reply": reply, "session_id": session_id, "error": None}
        if settings.tools_enabled:
            if trace:
                trace.mark("model_started")
            loop_key = idempotency.signature(key, message + "|loop", request_id)
            loop, duplicate = await idempotency.guard.run_once(
                loop_key,
                lambda: task_engine.run_tracked(
                    key,
                    f"task: {message[:60]}",
                    [],
                    lambda eng: tool_loop.run(
                        messages,
                        engine_task=eng,
                        session=key,
                        resume=_wants_resume(key, message),
                    ),
                    ok_of=lambda v: not v.get("error") and bool(v.get("reply")),
                ),
            )
            if trace:
                trace.mark("model_completed")
                trace.meta(
                    tool_calls=loop.get("tool_calls"),
                    rounds=loop.get("rounds"),
                    duplicate=duplicate,
                )
            if not loop.get("error") and loop.get("reply"):
                reply = loop["reply"]
                if duplicate:
                    reply = reply + " (duplicate request — this exact message was already handled; nothing was sent again.)"
                await _history_append(key, message, reply)
                return {"reply": reply, "session_id": session_id, "error": None}
            if loop.get("side_effects"):
                reply = (
                    f"I ran {loop['side_effects']} action(s) but could not finish the reply: "
                    f"{loop['error']}. I stopped instead of retrying, so nothing ran twice."
                )
                await _history_append(key, message, reply)
                return {"reply": reply, "session_id": session_id, "error": None}
        result = await nvidia_router.router.complete(messages)
        if not result["error"] and result["reply"] and not tool_loop._looks_like_tool_json(result["reply"]):
            await _history_append(key, message, result["reply"])
            return {"reply": result["reply"], "session_id": session_id, "error": None}
    fallback = await opencode_client.ask(
        message,
        session_id=session_id,
        model=model,
        agent=agent,
    )
    if not fallback["error"] and fallback["reply"]:
        await _history_append(key, message, fallback["reply"])
    return fallback


MAX_CHAINED = 5


async def _control_action(session: str, message: str) -> dict[str, Any]:
    """Map a control phrase onto the existing pause/resume/cancel methods."""
    text = (message or "").lower()
    if re.search(r"\b(?:resume|continue|carry on|chalu|wapas shuru|wapas chalu)\b", text):
        return task_engine.engine.resume(session)
    if re.search(r"\b(?:cancel|stop|abort|band karo|rahad do|rehne do)\b", text):
        return await task_engine.engine.cancel(session)
    return task_engine.engine.pause(session)


async def _enqueue_route(session: str, message: str, request_id: str | None) -> dict[str, Any]:
    """Classify a queued message, then control, chain or enqueue it."""
    kind = task_engine.classify_command(message)
    if kind == "control":
        action = await _control_action(session, message)
        return {"ok": bool(action.get("ok")), "classification": "control", "action": action}
    if kind == "follow_up" and task_engine.engine.active(session) is not None:
        result = task_engine.engine.chain(session, message, request_id)
        return {**result, "classification": "follow_up"}
    result = task_engine.engine.enqueue(session, message, request_id)
    return {**result, "classification": "new_task"}


async def _drain_queue(
    key: str,
    session_id: str | None,
    model: str | None,
    agent: str | None,
    request_id: str | None,
) -> list[dict[str, Any]]:
    """Run queued follow-ups through the same routing, at most MAX_CHAINED times."""
    results: list[dict[str, Any]] = []
    for _ in range(MAX_CHAINED):
        item = task_engine.engine.next_chained(key)
        if item is None:
            break
        message = str(item.get("message") or "")
        outcome = await _route_chat(
            key,
            message,
            session_id,
            model,
            agent,
            request_id=item.get("request_id") or request_id,
        )
        results.append(
            {"message": message, "reply": outcome.get("reply"), "error": outcome.get("error")}
        )
        if outcome.get("error"):
            task = task_engine.engine.create(key, f"chain: {message[:60]}", [])
            if task.finish(False, str(outcome["error"])[:300]):
                task_engine.engine._finish_bookkeeping(task)
                task_engine.engine._publish(
                    key,
                    "task_done",
                    {"task_id": task.id, "status": task.status, "detail": task.detail},
                )
            break
    return results


async def _drain_frames(
    key: str,
    session_id: str | None,
    model: str | None,
    agent: str | None,
    request_id: str | None,
) -> Any:
    """Run queued follow-ups inside the stream so their events interleave."""
    if not task_engine.engine.queue(key):
        return
    for item in await _drain_queue(key, session_id, model, agent, request_id):
        if item.get("error"):
            yield _sse("delta", {"type": "delta", "text": f"Chained run failed: {item['error']}"})
            return
        if item.get("reply"):
            yield _sse("delta", {"type": "delta", "text": item["reply"]})


@app.get("/health")
@app.get("/api/health")
async def health() -> dict[str, Any]:
    """Fast liveness probe.

    The OpenCode version is served from the probe cache, so this never spawns
    a CLI process and never blocks the event loop. The cache refreshes itself
    in the background.
    """
    return {
        "ok": True,
        "opencode": opencode_client.cached_version(),
        "model": settings.model,
        "agent": settings.agent,
        "workdir": str(settings.workdir),
        "probe": opencode_client.probe_state(),
    }


@app.get("/api/functions")
async def functions() -> dict[str, Any]:
    """Every callable function, built from the live tool registry."""
    return await asyncio.to_thread(functions_catalogue.build_functions)


@app.get("/api/help")
async def help_page() -> dict[str, Any]:
    """How to use Kyara, built from the registry and live capability checks."""
    return await asyncio.to_thread(functions_catalogue.build_help)


@app.get("/api/status")
async def status() -> dict[str, Any]:
    """Live capability status with truthful READY/LIMITED/REQUIRES statuses."""
    return await asyncio.to_thread(functions_catalogue.build_status)


@app.post("/api/chat")
async def chat(body: ChatRequest, background: BackgroundTasks) -> dict[str, Any]:
    key = body.session or "default"
    trace = timing.Trace("chat") if settings.timing_enabled else None
    if trace:
        trace.mark("request_received")
    await _history_reset(key)
    entry = await store.get(key)
    session_id = str(entry.get("session_id") or "") if entry else ""
    # Preference / correction / forget statements are handled durably here,
    # before intent routing: they must never reach the model loop.
    try:
        memory_event = memory.detect_and_store(body.message)
    except Exception:
        memory_event = None
    if memory_event is not None:
        if memory_event.get("ok"):
            reply = memory_event.get("message") or "Noted."
        else:
            reply = memory_event.get("message") or "I could not change that memory."
        await _history_append(key, body.message, reply)
        return {"reply": reply, "session_id": session_id, "error": None}
    try:
        result = await _route_chat(
            key, body.message, session_id or None, body.model, body.agent, trace, body.request_id
        )
    except (asyncio.CancelledError, task_engine.TaskCancelled):
        return {
            "reply": "Task stopped.",
            "session_id": session_id or None,
            "conversation": key,
            "error": "cancelled",
            "spoken": False,
            "chained": [],
            "timing_ms": None,
        }
    if not result["error"] and result["session_id"]:
        await store.set(key, str(result["session_id"]))
    reply = result["reply"]
    chained: list[dict[str, Any]] = []
    if not result["error"] and task_engine.engine.queue(key):
        chained = await _drain_queue(
            key, session_id or None, body.model, body.agent, body.request_id
        )
        if chained and chained[-1].get("reply"):
            reply = chained[-1]["reply"]
    spoken = False
    if reply and (body.speak is True or (settings.tts_enabled and body.speak is not False)):
        background.add_task(_speak_gated, key, reply)
        spoken = True
    if trace:
        trace.mark("text_delivered")
        trace.meta(spoken=spoken, error=bool(result["error"]))
        trace.emit()
    return {
        "reply": reply,
        "session_id": result["session_id"],
        "conversation": key,
        "error": result["error"],
        "spoken": spoken,
        "chained": chained,
        "timing_ms": trace.elapsed() if trace else None,
    }


class ResearchRequest(BaseModel):
    question: str
    mode: str = "deep"
    report_id: str | None = None
    request_id: str | None = None
    session: str | None = None


_last_report: dict[str, str] = {}
_RESEARCH_CANCEL: dict[str, asyncio.Event] = {}


def _research_cancel_event(session: str) -> asyncio.Event:
    return _RESEARCH_CANCEL.get(session) or asyncio.Event()


def _research_events(question: str, mode: str, report_id: str | None) -> AsyncIterator[str]:
    queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()

    def emit(stage: str, detail: str) -> None:
        queue.put_nowait((stage, detail))

    async def events() -> AsyncIterator[str]:
        task = asyncio.create_task(research.run_research(question, mode, emit, report_id))

        async def pump() -> None:
            while not task.done() or not queue.empty():
                try:
                    stage, detail = await asyncio.wait_for(queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                if stage == "done":
                    continue
                yield _sse(stage, {"type": stage, "detail": detail})

        try:
            async for chunk in pump():
                yield chunk
            record = await task
            yield _sse(
                "report",
                {
                    "type": "report",
                    "report_id": record["id"],
                    "sources": record["sources"],
                    "inaccessible": record["inaccessible"],
                    "searches": record["searches"],
                    "pages": record["pages"],
                    "report": record["report"],
                },
            )
            yield _sse("done", {"type": "done", "report_id": record["id"], "partial": False})
        except Exception as exc:
            task.cancel()
            yield _sse("error", {"type": "error", "error": f"research failed: {exc}"})

    return events()


@app.post("/api/research")
async def research_stream(body: ResearchRequest) -> StreamingResponse:
    if not body.question.strip():
        return JSONResponse({"error": "empty research question"}, status_code=400)
    if body.mode not in ("quick", "deep", "followup"):
        body.mode = "deep"
    if body.mode == "followup" and not body.report_id:
        return JSONResponse({"error": "followup requires report_id"}, status_code=400)

    async def events() -> AsyncIterator[str]:
        last = ""
        cancel_evt = asyncio.Event()
        _RESEARCH_CANCEL[body.session or "default"] = cancel_evt
        async for frame in _research_events(body.question.strip(), body.mode, body.report_id):
            if cancel_evt.is_set():
                yield 'event: error\ndata: {"error": "research cancelled by user"}\n\n'
                return
            last = frame
            yield frame
        if last:
            m = re.search(r'"report_id": "([a-f0-9]+)"', last)
            if m:
                _last_report[body.session or "default"] = m.group(1)

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "close"})


@app.post("/api/chat/stream")
async def chat_stream(body: ChatRequest) -> StreamingResponse:
    key = body.session or "default"

    async def events() -> AsyncIterator[str]:
        trace = timing.Trace("stream") if settings.timing_enabled else None
        if trace:
            trace.mark("request_received")
        # Preference / correction / forget statements are handled durably
        # before intent routing; they never reach the model loop.
        try:
            memory_event = memory.detect_and_store(body.message)
        except Exception:
            memory_event = None
        if memory_event is not None:
            reply = (
                (memory_event.get("message") or "Noted.")
                if memory_event.get("ok")
                else (memory_event.get("message") or "I could not change that memory.")
            )
            await _history_append(key, body.message, reply)
            yield _sse("delta", {"type": "delta", "text": reply})
            yield _sse("done", {"type": "done", "session_id": None, "partial": False})
            return
        if body.new:
            await store.reset(key)
            await _history_reset(key)
        entry = await store.get(key)
        session_id = str(entry.get("session_id") or "") if entry else ""
        auto_mode: str = "normal"
        if settings.autoroute_enabled:
            auto_mode = router_mode.classify(body.message, key in _last_report)
            yield _sse("route", {"type": "route", "mode": auto_mode})
            if auto_mode == "research":
                follow = router_mode.is_followup(body.message) and bool(_last_report.get(key))
                rid = _last_report.get(key) if follow else None
                last = ""
                cancel_evt = asyncio.Event()
                _RESEARCH_CANCEL[key] = cancel_evt
                async for frame in _research_events(body.message, "followup" if follow else "deep", rid):
                    if cancel_evt.is_set():
                        yield 'event: error\ndata: {"error": "research cancelled by user"}\n\n'
                        return
                    last = frame
                    yield frame
                if last:
                    m = re.search(r'"report_id": "([a-f0-9]+)"', last)
                    if m:
                        _last_report[key] = m.group(1)
                return
        if nvidia_router.router.enabled:
            if settings.fastpath_enabled and settings.tools_enabled:
                ctx = await context.store.get(key)
                intents = fastpath.match(body.message, ctx)
                if intents:
                    plan_key = idempotency.signature(
                        key,
                        body.message + "|" + ",".join(i.tool for i in intents),
                        body.request_id,
                    )
                    since = task_engine.engine.last_seq(key)
                    runner = asyncio.create_task(
                        idempotency.guard.run_once(
                            plan_key,
                            lambda: task_engine.run_tracked(
                                key,
                                f"fastpath: {body.message[:60]}",
                                [f"fastpath:{i.tool}" for i in intents],
                                lambda eng: fastpath.execute(intents),
                                ok_of=lambda v: bool(v.get("ok")),
                            ),
                        )
                    )
                    try:
                        while not runner.done():
                            events, since = await task_engine.engine.wait_event(
                                key, since, timeout=0.25
                            )
                            for ev in events:
                                yield _sse(str(ev.get("type")), ev)
                        payload, duplicate = await runner
                    except (task_engine.TaskCancelled, asyncio.CancelledError):
                        active = task_engine.engine.active(key)
                        runner_cancelled = active is not None and active.status == "cancelled"
                        if not runner.done():
                            runner.cancel()
                        if runner_cancelled:
                            yield _sse("delta", {"type": "delta", "text": "Task cancelled."})
                            yield _sse(
                                "done",
                                {"type": "done", "session_id": session_id, "partial": True},
                            )
                            return
                        raise
                    finally:
                        if not runner.done():
                            runner.cancel()
                    if (
                        payload.get("ok")
                        or _has_side_effect(intents)
                        or any(i.tool == "pc_learn" for i in intents)
                        or any(i.tool == "pc_screen_understand" for i in intents)
                    ):
                        reply = _fast_reply(payload)
                        if payload.get("ok"):
                            await _remember(key, intents, payload)
                        await _history_append(key, body.message, reply)
                        yield _sse("delta", {"type": "delta", "text": reply})
                        if trace:
                            trace.mark("text_delivered")
                            trace.meta(
                                fastpath=True,
                                tools=payload.get("tools"),
                                duplicate=duplicate,
                                request_id=body.request_id,
                            )
                            trace.emit()
                        async for frame in _drain_frames(
                            key, session_id or None, body.model, body.agent, body.request_id
                        ):
                            yield frame
                        yield _sse("done", {"type": "done", "session_id": session_id, "partial": False})
                        return
            if settings.stream_tools and settings.tools_enabled:
                messages = await _history_messages(key, body.message)
                loop_key = idempotency.signature(key, body.message + "|loop", body.request_id)
                since = task_engine.engine.last_seq(key)
                runner = asyncio.create_task(
                    idempotency.guard.run_once(
                        loop_key,
                        lambda: task_engine.run_tracked(
                            key,
                            f"task: {body.message[:60]}",
                            [],
                            lambda eng: tool_loop.run(
                                messages,
                                engine_task=eng,
                                session=key,
                                resume=_wants_resume(key, body.message),
                            ),
                            ok_of=lambda v: not v.get("error") and bool(v.get("reply")),
                        ),
                    )
                )
                try:
                    while not runner.done():
                        events, since = await task_engine.engine.wait_event(key, since, timeout=0.25)
                        for ev in events:
                            yield _sse(str(ev.get("type")), ev)
                    loop, duplicate = await runner
                except (task_engine.TaskCancelled, asyncio.CancelledError):
                    active = task_engine.engine.active(key)
                    runner_cancelled = active is not None and active.status == "cancelled"
                    if not runner.done():
                        runner.cancel()
                    if runner_cancelled:
                        yield _sse("delta", {"type": "delta", "text": "Task cancelled."})
                        yield _sse(
                            "done",
                            {"type": "done", "session_id": session_id, "partial": True},
                        )
                        return
                    raise
                finally:
                    if not runner.done():
                        runner.cancel()
                if not loop.get("error") and loop.get("reply"):
                    await _history_append(key, body.message, loop["reply"])
                    for word in loop["reply"].split(" "):
                        yield _sse("delta", {"type": "delta", "text": word + " "})
                    if trace:
                        trace.mark("text_delivered")
                        trace.meta(
                            tool_calls=loop.get("tool_calls"),
                            rounds=loop.get("rounds"),
                            duplicate=duplicate,
                        )
                        trace.emit()
                    async for frame in _drain_frames(
                        key, session_id or None, body.model, body.agent, body.request_id
                    ):
                        yield frame
                    yield _sse("done", {"type": "done", "session_id": session_id, "partial": False})
                    return
                if loop.get("side_effects"):
                    reply = (
                        f"I ran {loop['side_effects']} action(s) but could not finish the reply: "
                        f"{loop['error']}. I stopped instead of retrying, so nothing ran twice."
                    )
                    await _history_append(key, body.message, reply)
                    yield _sse("delta", {"type": "delta", "text": reply})
                    async for frame in _drain_frames(
                        key, session_id or None, body.model, body.agent, body.request_id
                    ):
                        yield frame
                    yield _sse("done", {"type": "done", "session_id": session_id, "partial": False})
                    return
            messages = await _history_messages(key, body.message)
            collected: list[str] = []
            failed = False
            async for kind, payload in nvidia_router.router.stream(messages):
                if kind == "delta":
                    collected.append(str(payload))
                    yield _sse("delta", {"type": "delta", "text": payload})
                elif kind == "done":
                    text = "".join(collected)
                    if text:
                        await _history_append(key, body.message, text)
                    if trace:
                        trace.mark("text_delivered")
                        trace.emit()
                    yield _sse("done", {"type": "done", "session_id": session_id, "partial": bool(payload.get("partial"))})
                elif kind == "error":
                    failed = True
            if not failed:
                return
            yield _sse("delta", {"type": "delta", "text": ""})
        async for event in opencode_client.stream(
            body.message,
            session_id=session_id or None,
            model=body.model,
            agent=body.agent,
        ):
            kind = str(event.get("type") or "message")
            if kind == "done":
                sid = str(event.get("session_id") or "")
                if sid:
                    await store.set(key, sid)
            yield _sse(kind, event)

    return StreamingResponse(
        _with_keepalive(events()),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/nvidia/status")
async def nvidia_status() -> dict[str, Any]:
    return {"enabled": nvidia_router.router.enabled, "models": nvidia_router.router.status()}


@app.get("/api/tools")
async def list_tools() -> dict[str, Any]:
    return {
        "enabled": settings.tools_enabled,
        "side_effects_allowed": settings.tools_allow_side_effects,
        "approval_timeout": settings.tools_approval_timeout,
        "max_rounds": settings.tools_max_rounds,
        "tools": [
            {
                "name": spec.name,
                "side_effecting": spec.side_effecting,
                "argument_sensitive": spec.argument_sensitive,
                "parameters": spec.parameters,
            }
            for spec in tools.REGISTRY.values()
        ],
    }


@app.get("/api/idempotency")
async def idempotency_status() -> dict[str, Any]:
    return idempotency.guard.stats()


@app.get("/api/execution")
async def execution_status() -> dict[str, Any]:
    return execution.stats()


@app.get("/api/tools/pending")
async def pending_approvals() -> dict[str, Any]:
    return {"pending": approval_broker.pending()}


@app.post("/api/tools/approve")
async def approve_tool(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    token = str(payload.get("token") or "").strip()
    if not token:
        return {"ok": False, "error": "token is required"}
    approved = bool(payload.get("approved"))
    client = request.client.host if request.client else "?"
    source = "|".join(
        [
            f"{client}:{getattr(request.client, 'port', '')}",
            str(request.headers.get("origin") or "-"),
            str(request.headers.get("referer") or "-"),
            str(request.headers.get("user-agent") or "-")[:60],
        ]
    )
    detail = await approval_broker.resolve_detail(token, approved, source)
    return {
        "ok": bool(detail.get("ok")),
        "token": token,
        "approved": approved,
        "reason": detail.get("reason"),
        "tool": detail.get("tool"),
    }


@app.get("/api/tools/approval-audit")
async def approval_audit() -> dict[str, Any]:
    return {"audit": approval_broker.audit()}


@app.post("/api/tools/approval-test")
async def approval_test() -> dict[str, Any]:
    """Create one dummy pending approval. Nothing is ever executed for it."""
    token = await approval_broker.request(
        "kyara_approval_test",
        {"dummy": True, "note": "no real action"},
        "This is only a test. No real-world action will happen.",
    )
    return {"ok": True, "token": token, "tool": "kyara_approval_test", "dummy": True}


@app.get("/api/task/status")
async def task_status(session: str = "default") -> dict[str, Any]:
    import task_checkpoint

    status = task_engine.engine.status(session)
    status["checkpoint"] = task_checkpoint.load_checkpoint(session)
    return status


@app.post("/api/task/pause")
async def task_pause(body: TaskControlRequest) -> dict[str, Any]:
    return task_engine.engine.pause(body.session)


@app.post("/api/task/resume")
async def task_resume(body: TaskControlRequest) -> dict[str, Any]:
    return task_engine.engine.resume(body.session)


@app.post("/api/task/cancel")
async def task_cancel(body: TaskControlRequest) -> dict[str, Any]:
    engine_result = await task_engine.engine.cancel(body.session)
    _research_cancel_event(body.session).set()
    killed = procreg.kill_all()
    return {**engine_result, "workers_killed": killed, "research_cancelled": True}


@app.post("/api/task/enqueue")
async def task_enqueue(body: TaskEnqueueRequest) -> dict[str, Any]:
    return await _enqueue_route(body.session, body.message, body.request_id)


@app.get("/api/task/events")
async def task_events(request: Request, session: str = "default", since: int = 0) -> Any:
    """Stream one session's task events as SSE with a 15s heartbeat."""

    async def frames() -> Any:
        cursor = since
        idle = 0.0
        try:
            while True:
                events, cursor = await task_engine.engine.wait_event(session, cursor, timeout=1.0)
                for ev in events:
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                if events:
                    idle = 0.0
                else:
                    idle += 1.0
                    if idle >= 15.0:
                        idle = 0.0
                        yield ": heartbeat\n\n"
                if await request.is_disconnected():
                    return
        except asyncio.CancelledError:
            return

    return StreamingResponse(frames(), media_type="text/event-stream")


@app.post("/api/speak")
async def speak(body: SpeakRequest) -> Any:
    if not body.text.strip():
        return JSONResponse(status_code=400, content={"error": "text is required"})
    return await tts.speak(body.text, voice=body.voice, rate=body.rate)


@app.post("/api/tts/audio")
async def tts_audio(body: SpeakRequest) -> Any:
    if not body.text.strip():
        return JSONResponse(status_code=400, content={"error": "text is required"})
    try:
        import tts_pocket
    except Exception as exc:
        return JSONResponse(status_code=503, content={"error": f"pocket-tts unavailable: {exc}"})
    result = await tts_pocket.synthesize(body.text, voice=body.voice)
    if not result.get("ok"):
        return JSONResponse(status_code=503, content={"error": result.get("detail", "synthesis failed")})
    return Response(
        content=result["wav"],
        media_type="audio/wav",
        headers={
            "X-Kyara-Voice": str(result.get("voice", "")),
            "X-Kyara-Rate": str(result.get("rate", "")),
            "Content-Disposition": 'inline; filename="kyara.wav"',
        },
    )


@app.post("/api/tts/stop")
async def tts_stop() -> dict[str, Any]:
    token = tts_stream.stop()
    return {"ok": True, "generation": token}


@app.get("/api/tts")
async def tts_status() -> dict[str, Any]:
    payload = {
        "enabled": settings.tts_enabled,
        "available": tts.available(),
        "voice": settings.tts_voice,
        "rate": settings.tts_rate,
        "skill": str(settings.pc_skill),
        "engine": settings.tts_engine,
    }
    try:
        import tts_pocket

        payload["pocket"] = tts_pocket.status()
    except Exception as exc:
        payload["pocket"] = {"installed": False, "detail": f"{type(exc).__name__}: {exc}"}
    return payload


@app.post("/api/tts/voice")
async def build_voice(body: VoiceRequest) -> Any:
    try:
        import tts_pocket
    except Exception as exc:
        return JSONResponse(status_code=503, content={"error": f"pocket-tts unavailable: {exc}"})
    result = await asyncio.to_thread(tts_pocket.build_voice, body.sample, body.name)
    if not result.get("ok"):
        return JSONResponse(status_code=400, content=result)
    return result


@app.get("/api/models")
async def models() -> dict[str, Any]:
    """Model list from the probe cache - never blocks on the OpenCode CLI."""
    found = await opencode_client.list_models()
    return {
        "models": found,
        "free": [name for name in found if name.startswith("opencode/")],
        "current": settings.model,
        "probe": opencode_client.probe_state(),
    }


@app.get("/api/sessions")
async def sessions() -> dict[str, Any]:
    return await store.all()


@app.post("/api/sessions/reset")
async def sessions_reset(body: ResetRequest) -> dict[str, bool]:
    return {"reset": await store.reset(body.session or "default")}


@app.get("/api/skills")
async def skills() -> list[dict[str, str]]:
    root = settings.workdir / ".opencode" / "skills"
    if not root.is_dir():
        return []
    found: list[dict[str, str]] = []
    for skill_file in sorted(root.glob("*/SKILL.md")):
        meta = _frontmatter(skill_file)
        found.append(
            {
                "name": meta.get("name") or skill_file.parent.name,
                "description": meta.get("description", ""),
                "path": str(skill_file),
            }
        )
    return found


def _cloud_remotes() -> dict[str, Any]:
    command = [sys.executable, str(settings.cloud_skill), "remotes", "list", "--json"]
    try:
        proc = subprocess.run(command, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": f"cloud skill failed: {exc}"}
    text = proc.stdout.decode("utf-8", "replace").strip()
    try:
        data = json.loads(text) if text else {}
    except json.JSONDecodeError:
        return {"ok": False, "error": "cloud skill returned unparsable json"}
    if proc.returncode != 0 or not data.get("ok"):
        return {"ok": False, "error": str(data.get("error") or "could not list remotes")}
    return data


async def _speak_gated(session: str, text: str) -> None:
    """Speak while telling the mic layer to ignore capture (echo protection).

    ``speaking`` is cleared in ``finally`` so a TTS failure can never leave the
    microphone permanently suppressed.
    """
    mic_state.set_speaking(session, True)
    try:
        await tts_stream.speak_async(text)
    finally:
        mic_state.set_speaking(session, False)


class MicRequest(BaseModel):
    session: str | None = None
    action: str = "state"


def _mic_publish(session: str, view: dict[str, Any]) -> None:
    try:
        task_engine.engine._publish(session or "default", "mic_state", view)
    except Exception:
        pass


@app.get("/api/permissions")
async def permissions_snapshot() -> dict:
    import permissions

    return permissions.snapshot()


@app.get("/api/permissions/audit")
async def permissions_audit(limit: int = 50) -> dict:
    import permissions

    return {"entries": permissions.recent_audit(limit)}


@app.post("/api/permissions/level")
async def permissions_set_level(body: dict) -> dict:
    import permissions

    return permissions.set_level(str(body.get("tool") or ""), body.get("level"))


@app.post("/api/permissions/clear")
async def permissions_clear_level(body: dict) -> dict:
    import permissions

    return permissions.clear_level(str(body.get("tool") or ""))


@app.get("/api/apihub/catalog")
async def apihub_catalog() -> dict:
    import api_hub_core

    return {"ok": True, "catalog": api_hub_core.snapshot()}


@app.get("/api/apihub/status")
async def apihub_status() -> dict:
    import api_hub_core

    return {"ok": True, "status": api_hub_core.status()}


@app.get("/api/apihub/usage")
async def apihub_usage() -> dict:
    import api_hub_core

    return {"ok": True, "usage": api_hub_core.usage_snapshot()}


@app.get("/api/apihub/audit")
async def apihub_audit(limit: int = 50) -> dict:
    import api_hub_core

    return {"ok": True, "entries": api_hub_core.recent_audit(limit)}


@app.get("/api/mic/state")
async def mic_state_get(session: str = "default") -> dict[str, Any]:
    return mic_state.state(session)


@app.post("/api/mic/state")
async def mic_state_post(body: MicRequest) -> dict[str, Any]:
    """Persistent listening toggle. Actions: on, off, toggle, speaking_start,
    speaking_end, error, clear_error, reset."""
    session = body.session or "default"
    action = (body.action or "state").strip().lower()
    if action == "on":
        view = mic_state.set_enabled(session, True)
    elif action == "off":
        view = mic_state.set_enabled(session, False)
    elif action == "toggle":
        view = mic_state.toggle(session)
    elif action == "speaking_start":
        view = mic_state.set_speaking(session, True)
    elif action == "speaking_end":
        view = mic_state.set_speaking(session, False)
    elif action == "error":
        view = mic_state.set_error(session, body.action and "microphone error" or "microphone error")
    elif action == "clear_error":
        view = mic_state.clear_error(session)
    elif action == "reset":
        view = mic_state.reset(session)
    else:
        view = mic_state.state(session)
    _mic_publish(session, view)
    return view


@app.on_event("startup")
async def pairing_startup() -> None:
    # Blocking tool work (subprocess automation, UIA, CDP, capture) runs through
    # asyncio.to_thread. The default pool is min(32, cpu+4) — only 8 threads on a
    # 4-core box — and a few stuck calls there starve every later tool, which is
    # what surfaced as "pc_open_first timed out" in the main UI while the same
    # command succeeded elsewhere. A dedicated, larger pool removes that queue.
    try:
        from concurrent.futures import ThreadPoolExecutor

        loop = asyncio.get_running_loop()
        loop.set_default_executor(
            ThreadPoolExecutor(max_workers=32, thread_name_prefix="kyara-tool")
        )
    except Exception:
        pass
    try:
        import sysmon

        sysmon.start()
    except Exception:
        pass
    await asyncio.to_thread(pairing.sweep_orphans)
    asyncio.create_task(_warm_tts())
    # Warm the OpenCode version/model probes off the request path so the
    # first /api/models call is served from cache instead of blocking for
    # the CLI's ~13s startup.
    try:
        await opencode_client.prewarm()
    except Exception:
        pass


async def _warm_tts() -> None:
    try:
        import tts_pocket

        if tts_pocket.available() and tts_pocket.voice_ready():
            await asyncio.to_thread(tts_pocket._load_model)
            await asyncio.to_thread(tts_pocket._state_for, None)
    except Exception:
        pass


@app.on_event("shutdown")
async def pairing_shutdown() -> None:
    await pairing.shutdown()


@app.get("/pair")
async def pair_page_route() -> HTMLResponse:
    return HTMLResponse(pair_page.PAGE)


@app.post("/api/pair/start")
async def pair_start(body: PairStartRequest) -> Any:
    result = await pairing.start(body.name, body.type or "drive")
    if not result.get("ok"):
        return JSONResponse(
            status_code=int(result.get("status") or 400),
            content={
                "error": result.get("error", "pairing failed"),
                "session": result.get("session", ""),
            },
        )
    return result


@app.post("/api/pair/complete")
async def pair_complete(body: PairCompleteRequest) -> Any:
    result = await pairing.complete(body.session, body.token)
    if not result.get("ok"):
        return JSONResponse(
            status_code=int(result.get("status") or 400),
            content={"error": result.get("error", "pairing failed")},
        )
    return result


@app.get("/api/pair/status")
async def pair_status(session: str) -> Any:
    result = await pairing.status(session)
    if not result.get("ok"):
        return JSONResponse(
            status_code=404,
            content={"error": result.get("error", "unknown pairing session")},
        )
    return result


@app.post("/api/pair/cancel")
async def pair_cancel(body: PairSessionRequest) -> Any:
    result = await pairing.cancel(body.session)
    if not result.get("ok"):
        return JSONResponse(
            status_code=404,
            content={"error": result.get("error", "unknown pairing session")},
        )
    return result


@app.get("/api/remotes")
async def remotes() -> Any:
    binary = pairing.rclone_binary()
    if binary is None:
        return JSONResponse(
            status_code=503,
            content={"error": "rclone binary not found; install rclone or set KYARA_RCLONE_BIN"},
        )
    result = await asyncio.to_thread(_cloud_remotes)
    if not result.get("ok"):
        return JSONResponse(
            status_code=503,
            content={"error": result.get("error", "could not list remotes")},
        )
    return {
        "remotes": result.get("remotes", []),
        "rclone": binary,
        "config": result.get("config", ""),
    }


if __name__ == "__main__":
    uvicorn.run(app, host=settings.host, port=settings.port)
