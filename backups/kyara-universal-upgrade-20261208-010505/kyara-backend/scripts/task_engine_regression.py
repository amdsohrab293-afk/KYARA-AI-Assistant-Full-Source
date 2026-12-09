"""Task engine regression: lifecycle, steps, gates, queue and events.

Mocked and in-process. No network, no services, no side effects. Run from the
kyara-backend directory so the project imports resolve.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import policy
import task_engine
import tasks

CHECKS = 0
FAILED = 0


def check(label: str, condition: bool, detail: str = "") -> None:
    global CHECKS, FAILED
    CHECKS += 1
    if condition:
        print(f"PASS {label}")
    else:
        FAILED += 1
        print(f"FAIL {label} {detail}")


def session(n: int) -> str:
    return f"t1-test-{n}"


async def test_lifecycle() -> None:
    key = session(1)

    async def factory(eng: task_engine.Task) -> dict:
        return {"ok": True}

    value = await task_engine.run_tracked(key, "lifecycle", ["a"], factory, ok_of=lambda v: v["ok"])
    state = task_engine.engine.status(key)
    types = [e["type"] for e in state["recent_events"]]
    check("1 value returned", value == {"ok": True}, str(value))
    check("1 task_started published", "task_started" in types, str(types))
    check(
        "1 task_done completed",
        any(e["type"] == "task_done" and e.get("status") == "completed" for e in state["recent_events"]),
        str(types),
    )
    check("1 active cleared", state["active"] is None, str(state["active"]))
    check("1 history has one entry", len(state["history"]) == 1, str(state["history"]))


async def test_dynamic_steps() -> None:
    key = session(2)
    task = task_engine.engine.create(key, "dynamic")
    task.step_begin("pc_apps", {})
    task.step_end("pc_apps", ok=True, detail="listed")
    steps = task.to_json()["steps"]
    check("2 one step recorded", len(steps) == 1, str(steps))
    check("2 step done", steps[0]["status"] == "done", str(steps))
    check("2 step detail kept", steps[0]["detail"] == "listed", str(steps))


async def test_approval_event() -> None:
    key = session(3)
    task = task_engine.engine.create(key, "approval")
    task.approval_pre("pc_whatsapp_send", {"contact": "x"}, policy.SENSITIVE_SIDE_EFFECT)
    events = task_engine.engine.status(key)["recent_events"]
    hit = [e for e in events if e["type"] == "awaiting_approval"]
    check("3 awaiting_approval published", len(hit) == 1, str(events))
    check(
        "3 category carried",
        bool(hit) and hit[0].get("category") == policy.SENSITIVE_SIDE_EFFECT,
        str(hit),
    )
    check(
        "3 policy gates whatsapp send",
        policy.requires_approval(policy.classify("pc_whatsapp_send")) is True,
    )


async def test_pause_resume() -> None:
    key = session(4)
    task = task_engine.engine.create(key, "pause")
    paused = task_engine.engine.pause(key)
    check("4 pause ok", paused.get("ok") is True, str(paused))
    check("4 status paused", task_engine.engine.status(key)["active"]["status"] == "paused")
    blocked = False
    try:
        await asyncio.wait_for(task.gate(), 0.5)
    except asyncio.TimeoutError:
        blocked = True
    check("4 gate blocks while paused", blocked)
    resumed = task_engine.engine.resume(key)
    check("4 resume ok", resumed.get("ok") is True, str(resumed))
    await asyncio.wait_for(task.gate(), 0.5)
    check("4 gate passes after resume", True)
    task_engine.engine.pause(key)
    await task_engine.engine.cancel(key)
    raised = False
    try:
        await task.gate()
    except task_engine.TaskCancelled:
        raised = True
    check("4 gate raises after cancel", raised)


async def test_runner_cancel() -> None:
    key = session(5)

    async def factory(eng: task_engine.Task) -> dict:
        while True:
            await eng.gate()
            await asyncio.sleep(0.05)

    runner = asyncio.create_task(task_engine.run_tracked(key, "cancel", [], factory))
    await asyncio.sleep(0.2)
    result = await task_engine.engine.cancel(key)
    check("5 cancel ok", result.get("ok") is True, str(result))
    caught = ""
    try:
        await runner
    except (task_engine.TaskCancelled, asyncio.CancelledError):
        caught = "cancelled"
    check("5 runner stopped", caught == "cancelled", caught)
    state = task_engine.engine.status(key)
    check("5 no active task", state["active"] is None, str(state["active"]))
    check(
        "5 history cancelled",
        bool(state["history"]) and state["history"][-1]["status"] == "cancelled",
        str(state["history"]),
    )
    check(
        "5 task_done cancelled event",
        any(e["type"] == "task_done" and e.get("status") == "cancelled" for e in state["recent_events"]),
        str([e["type"] for e in state["recent_events"]]),
    )


async def test_queue() -> None:
    key = session(6)
    eng = task_engine.engine
    first = eng.enqueue(key, "find papa")
    check("6 enqueue ok", first.get("ok") is True and first.get("position") == 1, str(first))
    dup = eng.enqueue(key, "find papa!")
    check("6 duplicate_recent", dup.get("reason") == "duplicate_recent", str(dup))
    check("6 rid first", eng.enqueue(key, "open chrome", "r1").get("ok") is True)
    check("6 rid duplicate", eng.enqueue(key, "open chrome", "r1").get("reason") == "duplicate_request_id")
    for i in range(20):
        eng.enqueue(key, f"cmd {i}")
    full = eng.enqueue(key, "one more")
    check("6 queue_full", full.get("reason") == "queue_full", str(full))
    drained = eng.drain(key)
    check("6 drain fifo", drained[0]["message"] == "find papa", str(drained[:1]))
    check("6 drain empties", eng.queue(key) == [], str(eng.queue(key)))
    again = eng.enqueue(key, "find papa")
    check("6 enqueue after drain", again.get("ok") is True, str(again))


async def test_tasks_integration() -> None:
    key = session(7)
    eng = task_engine.engine.create(key, "plan")
    eng.begin()
    outcome = await tasks.run([{"tool": "pc_doctor", "arguments": {}}], engine_task=eng)
    steps = eng.to_json()["steps"]
    check("7 plan ok", outcome.get("ok") is True, str(outcome)[:200])
    check(
        "7 pc_doctor step done",
        any(s["name"] == "pc_doctor" and s["status"] == "done" for s in steps),
        str(steps),
    )


async def test_idempotent_finish() -> None:
    key = session(8)
    task = task_engine.engine.create(key, "finish")
    check("8 first finish transitions", task.finish(True) is True)
    check("8 second finish ignored", task.finish(False) is False)
    check("8 stays completed", task.status == "completed", task.status)
    other = task_engine.engine.create(key, "finish-cancel")
    await task_engine.engine.cancel(key)
    check("8 cancel then finish ignored", other.finish(True) is False)
    check("8 stays cancelled", other.status == "cancelled", other.status)


async def test_wait_event() -> None:
    key = session(9)
    eng = task_engine.engine
    for i in range(3):
        eng._publish(key, "probe", {"n": i})
    events, cursor = await eng.wait_event(key, 0, timeout=0.2)
    check("9 three events", len(events) == 3, str(len(events)))
    check("9 cursor advanced", cursor == events[-1]["seq"], str(cursor))
    empty, same = await eng.wait_event(key, cursor, timeout=0.2)
    check("9 no new events", empty == [] and same == cursor, str((empty, same)))


async def main() -> int:
    await test_lifecycle()
    await test_dynamic_steps()
    await test_approval_event()
    await test_pause_resume()
    await test_runner_cancel()
    await test_queue()
    await test_tasks_integration()
    await test_idempotent_finish()
    await test_wait_event()
    print(f"task engine: {CHECKS - FAILED}/{CHECKS} checks passed")
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
