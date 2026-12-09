from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

import policy
import tools

INPUT_TOOLS = {
    "pc_win_click",
    "pc_win_type",
    "pc_win_keys",
    "pc_whatsapp_compose",
    "pc_whatsapp_send",
    "pc_youtube_play",
    "pc_media",
}

MAX_TASKS = 12
TASK_TIMEOUT = 90.0


@dataclass
class Task:
    index: int
    tool: str
    arguments: dict[str, Any]
    depends_on: list[int] = field(default_factory=list)
    status: str = "pending"
    ok: bool = False
    detail: str = ""
    started_ms: float = 0.0
    finished_ms: float = 0.0


def _parse(raw: Any) -> list[Task]:
    tasks: list[Task] = []
    if not isinstance(raw, list):
        return tasks
    for index, item in enumerate(raw[:MAX_TASKS]):
        if not isinstance(item, dict):
            continue
        name = str(item.get("tool") or "").strip()
        if not name:
            continue
        arguments = item.get("arguments")
        depends = item.get("depends_on")
        tasks.append(
            Task(
                index=index,
                tool=name,
                arguments=arguments if isinstance(arguments, dict) else {},
                depends_on=[int(d) for d in depends if isinstance(d, int)] if isinstance(depends, list) else [],
            )
        )
    return tasks


async def run(raw: Any, engine_task: Any | None = None) -> dict[str, Any]:
    """Execute an ordered plan.

    Independent tasks run concurrently. A task with depends_on waits for those
    indices. Input-injecting tools are serialized through one lock so two
    keystroke streams can never interleave. A failed task does not cancel
    unrelated tasks; dependents are skipped and reported. An optional
    ``engine_task`` adds a pause/cancel gate and one step per planned task.
    """
    tasks = _parse(raw)
    if not tasks:
        return {"ok": False, "message": "no tasks supplied", "tasks": []}

    input_lock = asyncio.Lock()
    by_index = {t.index: t for t in tasks}

    async def execute_one(task: Task) -> None:
        for dep in task.depends_on:
            parent = by_index.get(dep)
            if parent is None:
                task.status = "skipped"
                task.detail = f"unknown dependency {dep}"
                if engine_task is not None:
                    engine_task.step_begin(task.tool, task.arguments)
                    engine_task.step_end(
                        task.tool, ok=False, detail=task.detail, forced_status="skipped"
                    )
                return
            while parent.status in {"pending", "running"}:
                await asyncio.sleep(0.05)
            if not parent.ok:
                task.status = "skipped"
                task.detail = f"dependency {dep} did not succeed"
                if engine_task is not None:
                    engine_task.step_begin(task.tool, task.arguments)
                    engine_task.step_end(
                        task.tool, ok=False, detail=task.detail, forced_status="skipped"
                    )
                return
        if engine_task is not None:
            await engine_task.gate()
        spec = tools.get(task.tool)
        if spec is None:
            task.status = "failed"
            task.detail = f"unknown tool {task.tool}"
            return
        task.status = "running"
        task.started_ms = round(time.monotonic() * 1000.0, 1)
        if engine_task is not None:
            engine_task.step_begin(task.tool, task.arguments)
            category = policy.classify(task.tool, arguments=task.arguments)
            if policy.requires_approval(category):
                engine_task.approval_pre(task.tool, task.arguments, category)
        try:
            if task.tool in INPUT_TOOLS:
                async with input_lock:
                    result = await asyncio.wait_for(
                        tools.execute(task.tool, task.arguments), timeout=TASK_TIMEOUT
                    )
            else:
                result = await asyncio.wait_for(tools.execute(task.tool, task.arguments), timeout=TASK_TIMEOUT)
            task.ok = result.ok
            task.detail = result.content[:300]
            task.status = "done" if result.ok else "failed"
        except asyncio.TimeoutError:
            task.status = "failed"
            task.detail = f"timed out after {TASK_TIMEOUT}s"
        except Exception as exc:
            task.status = "failed"
            task.detail = f"{type(exc).__name__}: {exc}"
        finally:
            task.finished_ms = round(time.monotonic() * 1000.0, 1)
            if engine_task is not None and task.status in {"done", "failed"}:
                engine_task.step_end(task.tool, ok=task.ok, detail=task.detail)

    await asyncio.gather(*[execute_one(t) for t in tasks], return_exceptions=True)

    done = [t for t in tasks if t.status == "done"]
    failed = [t for t in tasks if t.status == "failed"]
    skipped = [t for t in tasks if t.status == "skipped"]
    sensitive = [t.tool for t in tasks if policy.requires_approval(policy.classify(t.tool))]
    return {
        "ok": not failed and not skipped,
        "message": f"{len(done)} done, {len(failed)} failed, {len(skipped)} skipped",
        "partial": bool(failed or skipped) and bool(done),
        "sensitive_tools": sensitive,
        "tasks": [
            {
                "index": t.index,
                "tool": t.tool,
                "status": t.status,
                "ok": t.ok,
                "detail": t.detail,
                "ms": round(t.finished_ms - t.started_ms, 1) if t.finished_ms else None,
            }
            for t in tasks
        ],
    }
