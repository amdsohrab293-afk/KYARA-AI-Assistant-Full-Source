"""Task engine core: lifecycle, steps, pause/resume/cancel, queue and events.

Stdlib only and free of project imports so it can be reasoned about in
isolation. Every mutation is local; publishing goes through the engine so a
session always has one ordered event stream.
"""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Awaitable

PENDING = "pending"
RUNNING = "running"
PAUSED = "paused"
CANCELLED = "cancelled"
COMPLETED = "completed"
FAILED = "failed"

TERMINAL = {CANCELLED, COMPLETED, FAILED}

MAX_SESSIONS = 50
MAX_HISTORY = 10
MAX_EVENTS = 100
MAX_QUEUE = 20
DEDUPE_WINDOW = 60.0

_PUNCT = re.compile(r"[^\w\s]+", re.UNICODE)
_SPACE = re.compile(r"\s+")


class TaskCancelled(Exception):
    """Raised by Task.gate() once the task has been cancelled."""


def _now_ms() -> float:
    return round(time.time() * 1000, 1)


def _normalise(text: str) -> str:
    return _SPACE.sub(" ", _PUNCT.sub(" ", text.lower())).strip()


# Control verbs: pause/resume/cancel/stop/wait, English plus common Hinglish.
_CONTROL = re.compile(
    r"\b(?:pause|hold on|wait|ruko|ruk|rok do|thoda ruk|"
    r"resume|continue|carry on|chalu|wapas shuru|wapas chalu|"
    r"cancel|stop|abort|band karo|rahad do|rehne do)\b",
    re.IGNORECASE,
)
# Anaphora and continuation markers that point back at earlier work.
_ANAPHORA = re.compile(r"\b(?:that|this|same|it|those|these)\b", re.IGNORECASE)
_ORDINAL = re.compile(
    r"\b(?:first|second|third|fourth|fifth|last)\s+(?:one|result|item|option|link|file)\b",
    re.IGNORECASE,
)
_CONNECTOR = re.compile(
    r"^(?:also|then|and then|after that|next|phir|uske baad)\b", re.IGNORECASE
)


def classify_command(text: str) -> str:
    """Classify a message as "control", "follow_up" or "new_task"."""
    body = (text or "").strip()
    if not body:
        return "new_task"
    if _CONTROL.search(body):
        return "control"
    if _CONNECTOR.search(body) or _ORDINAL.search(body) or _ANAPHORA.search(body):
        return "follow_up"
    return "new_task"


@dataclass
class Step:
    name: str
    arguments: dict[str, Any]
    status: str = PENDING
    detail: str = ""
    started_ms: float = 0.0
    finished_ms: float = 0.0


@dataclass
class Task:
    id: str
    session: str
    title: str
    steps: list[Step]
    status: str = PENDING
    detail: str = ""
    created_ms: float = 0.0
    updated_ms: float = 0.0
    phase: str = ""
    budget: dict[str, Any] = field(default_factory=dict)
    waiting_approval: bool = False
    resuming: bool = False
    _cancel: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    _paused: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    _runner: asyncio.Task | None = field(default=None, repr=False)
    engine: "TaskEngine | None" = field(default=None, repr=False)

    async def gate(self) -> None:
        """Block while paused; raise TaskCancelled once cancelled."""
        if self._cancel.is_set():
            raise TaskCancelled(self.id)
        while self._paused.is_set():
            if self._cancel.is_set():
                raise TaskCancelled(self.id)
            await asyncio.sleep(0.2)
        if self._cancel.is_set():
            raise TaskCancelled(self.id)

    def begin(self) -> None:
        self.status = RUNNING
        self._touch()

    def step_begin(self, name: str, arguments: dict[str, Any] | None = None) -> Step:
        step = Step(name=name, arguments=dict(arguments or {}), status=RUNNING, started_ms=_now_ms())
        self.steps.append(step)
        self._touch()
        return step

    def step_end(
        self,
        name: str,
        ok: bool,
        detail: str = "",
        forced_status: str | None = None,
    ) -> None:
        target: Step | None = None
        for step in reversed(self.steps):
            if step.name == name and step.status == RUNNING:
                target = step
                break
        if target is None:
            for step in reversed(self.steps):
                if step.name == name:
                    target = step
                    break
        if target is None:
            return
        target.status = forced_status or ("done" if ok else FAILED)
        target.detail = (detail or "")[:300]
        target.finished_ms = _now_ms()
        self.waiting_approval = False
        self._touch()

    def set_phase(
        self,
        phase: str,
        *,
        waiting_approval: bool | None = None,
        resuming: bool | None = None,
    ) -> None:
        self.phase = str(phase or "")[:48]
        if waiting_approval is not None:
            self.waiting_approval = bool(waiting_approval)
        if resuming is not None:
            self.resuming = bool(resuming)
        self._touch()

    def set_budget(self, budget: dict[str, Any]) -> None:
        self.budget = dict(budget or {})
        self._touch()

    def approval_pre(self, name: str, arguments: dict[str, Any], category: str) -> None:
        """Announce that this step is waiting on the approval broker."""
        self.waiting_approval = True
        self.phase = "awaiting_approval"
        self._touch()
        if self.engine is not None:
            self.engine._publish(
                self.session,
                "awaiting_approval",
                {"task_id": self.id, "step": name, "category": category},
            )

    def finish(self, ok: bool, detail: str = "") -> bool:
        """Transition to a terminal status once. Returns True if it transitioned."""
        if self.status in TERMINAL:
            return False
        self.status = COMPLETED if ok else FAILED
        self.detail = (detail or "")[:300]
        self.waiting_approval = False
        self._touch()
        return True

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "session": self.session,
            "title": self.title,
            "status": self.status,
            "detail": self.detail,
            "phase": self.phase,
            "budget": dict(self.budget),
            "waiting_approval": self.waiting_approval,
            "resuming": self.resuming,
            "created_ms": self.created_ms,
            "updated_ms": self.updated_ms,
            "steps": [
                {
                    "name": step.name,
                    "status": step.status,
                    "detail": step.detail,
                    "ms": round(step.finished_ms - step.started_ms, 1)
                    if step.finished_ms and step.started_ms
                    else None,
                }
                for step in self.steps
            ],
        }

    def _touch(self) -> None:
        self.updated_ms = _now_ms()


class TaskEngine:
    def __init__(self) -> None:
        self._active: dict[str, Task] = {}
        self._history: dict[str, deque] = {}
        self._events: dict[str, deque] = {}
        self._queues: dict[str, list[dict]] = {}
        self._queue_ids: dict[str, set] = {}
        self._queue_text: dict[str, list[tuple[str, float]]] = {}
        self._seq: int = 0
        self._sessions: deque = deque(maxlen=MAX_SESSIONS)

    def create(self, session: str, title: str, step_names: list[str] | None = None) -> Task:
        task = Task(
            id=uuid.uuid4().hex[:12],
            session=session,
            title=title,
            steps=[Step(name=name, arguments={}) for name in (step_names or [])],
            created_ms=_now_ms(),
            updated_ms=_now_ms(),
            engine=self,
        )
        self._active[session] = task
        if session in self._sessions:
            self._sessions.remove(session)
        self._sessions.append(session)
        while len(self._sessions) > MAX_SESSIONS:
            self._evict(self._sessions[0])
        self._publish(
            session,
            "task_started",
            {"task_id": task.id, "title": title, "steps": [s.name for s in task.steps]},
        )
        return task

    def _evict(self, session: str) -> None:
        self._sessions.remove(session)
        self._history.pop(session, None)
        self._events.pop(session, None)
        self._queues.pop(session, None)
        self._queue_ids.pop(session, None)
        self._queue_text.pop(session, None)

    def active(self, session: str) -> Task | None:
        return self._active.get(session)

    def attach(self, task: Task, runner: asyncio.Task | None) -> None:
        task._runner = runner

    def _publish(self, session: str, type_: str, payload: dict[str, Any]) -> dict[str, Any]:
        self._seq += 1
        event = {"seq": self._seq, "type": type_, "ts": round(time.time(), 3), "session": session, **payload}
        self._events.setdefault(session, deque(maxlen=MAX_EVENTS)).append(event)
        return event

    async def wait_event(self, session: str, since: int, timeout: float) -> tuple[list[dict], int]:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            events = [e for e in self._events.get(session, ()) if e["seq"] > since]
            if events:
                return events, events[-1]["seq"]
            if time.monotonic() >= deadline:
                return [], since
            await asyncio.sleep(0.05)

    def last_seq(self, session: str) -> int:
        events = self._events.get(session)
        return events[-1]["seq"] if events else 0

    def pause(self, session: str) -> dict[str, Any]:
        task = self._active.get(session)
        if task is None or task.status in TERMINAL:
            return {"ok": False, "reason": "no_active_task"}
        task._paused.set()
        task.status = PAUSED
        task._touch()
        self._publish(session, "task_paused", {"task_id": task.id})
        return {"ok": True, "status": PAUSED, "note": "takes effect at the next step boundary"}

    def resume(self, session: str) -> dict[str, Any]:
        task = self._active.get(session)
        if task is None or task.status in TERMINAL:
            return {"ok": False, "reason": "no_active_task"}
        task._paused.clear()
        if task.status == PAUSED:
            task.status = RUNNING
        task._touch()
        self._publish(session, "task_resumed", {"task_id": task.id})
        return {"ok": True, "status": task.status}

    async def cancel(self, session: str) -> dict[str, Any]:
        task = self._active.get(session)
        if task is None or task.status in TERMINAL:
            return {"ok": False, "reason": "no_active_task"}
        task._cancel.set()
        task._paused.clear()
        task.status = CANCELLED
        task.detail = "cancelled by user"
        task._touch()
        self._publish(session, "task_cancelled", {"task_id": task.id})
        self._publish(session, "task_done", {"task_id": task.id, "status": CANCELLED})
        self._finish_bookkeeping(task)
        runner = task._runner
        if runner is not None and not runner.done():
            runner.cancel()
        return {"ok": True, "status": CANCELLED}

    def _finish_bookkeeping(self, task: Task) -> None:
        self._history.setdefault(task.session, deque(maxlen=MAX_HISTORY)).append(
            {
                "id": task.id,
                "title": task.title,
                "status": task.status,
                "detail": task.detail,
                "finished_ms": _now_ms(),
            }
        )
        if self._active.get(task.session) is task:
            self._active.pop(task.session, None)

    def enqueue(self, session: str, message: str, request_id: str | None = None) -> dict[str, Any]:
        if not isinstance(message, str) or not message.strip():
            return {"ok": False, "reason": "empty_message"}
        ids = self._queue_ids.setdefault(session, set())
        if request_id and request_id in ids:
            return {"ok": False, "reason": "duplicate_request_id"}
        queue = self._queues.setdefault(session, [])
        texts = self._queue_text.setdefault(session, [])
        now = time.time()
        texts[:] = [(text, ts) for text, ts in texts if now - ts <= DEDUPE_WINDOW]
        normalised = _normalise(message)
        if any(text == normalised for text, _ in texts):
            return {"ok": False, "reason": "duplicate_recent"}
        if len(queue) >= MAX_QUEUE:
            return {"ok": False, "reason": "queue_full"}
        queue.append({"message": message, "request_id": request_id, "queued_at": now})
        if request_id:
            ids.add(request_id)
        texts.append((normalised, now))
        self._publish(session, "command_queued", {"position": len(queue)})
        return {"ok": True, "position": len(queue)}

    def queue(self, session: str) -> list[dict]:
        return list(self._queues.get(session, []))

    def chain(self, session: str, message: str, request_id: str | None = None) -> dict[str, Any]:
        """Enqueue a follow-up that continues the active task. Same limits and dedupe."""
        result = self.enqueue(session, message, request_id)
        if result.get("ok"):
            queue = self._queues.get(session, [])
            if queue:
                queue[-1]["chain"] = True
        return result

    def next_chained(self, session: str) -> dict[str, Any] | None:
        """Pop the oldest queued item, chain or not, keeping FIFO order."""
        queue = self._queues.get(session, [])
        if not queue:
            return None
        item = queue.pop(0)
        if item.get("request_id"):
            self._queue_ids.setdefault(session, set()).discard(item["request_id"])
        return item

    def drain(self, session: str) -> list[dict]:
        queue = self._queues.get(session, [])
        drained = list(queue)
        queue.clear()
        ids = self._queue_ids.setdefault(session, set())
        for item in drained:
            if item.get("request_id"):
                ids.discard(item["request_id"])
        self._queue_text[session] = []
        return drained

    def status(self, session: str) -> dict[str, Any]:
        task = self._active.get(session)
        return {
            "active": task.to_json() if task is not None else None,
            "queue": self.queue(session),
            "history": list(self._history.get(session, ()))[-MAX_HISTORY:],
            "recent_events": list(self._events.get(session, ()))[-20:],
        }

    def history(self, session: str) -> list[dict]:
        return list(self._history.get(session, ()))


engine = TaskEngine()


async def run_tracked(
    session: str,
    title: str,
    step_names: list[str],
    exec_factory: Callable[[Task], Awaitable[Any]],
    ok_of: Callable[[Any], bool] | None = None,
) -> Any:
    """Run one unit of work as a tracked task, publishing start and done."""
    task = engine.create(session, title, step_names)
    engine.attach(task, asyncio.current_task())
    try:
        await task.gate()
        task.status = RUNNING
        task._touch()
        value = await exec_factory(task)
        ok = bool(ok_of(value)) if ok_of else True
        if task.finish(ok, ""):
            engine._finish_bookkeeping(task)
            engine._publish(session, "task_done", {"task_id": task.id, "status": task.status})
        return value
    except TaskCancelled:
        raise
    except asyncio.CancelledError:
        if task.finish(False, "cancelled"):
            engine._finish_bookkeeping(task)
            engine._publish(session, "task_done", {"task_id": task.id, "status": task.status})
        raise
    except Exception as exc:
        if task.finish(False, f"{type(exc).__name__}: {exc}"):
            engine._finish_bookkeeping(task)
            engine._publish(session, "task_done", {"task_id": task.id, "status": task.status})
        raise
