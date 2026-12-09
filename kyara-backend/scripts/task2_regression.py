"""T2 regression: classification, chaining, settings pages, policy, app resolve.

Mocked and in-process. No network, no subprocess, no services. Run from the
kyara-backend directory so the project imports resolve.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".opencode" / "skills" / "pc-control" / "scripts"))

import policy
import task_engine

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
    return f"t2-test-{n}"


def test_classify() -> None:
    cases = [
        ("pause", "control"),
        ("stop it", "control"),
        ("ruko", "control"),
        ("rok do", "control"),
        ("chalu karo", "control"),
        ("wapas shuru", "control"),
        ("cancel", "control"),
        ("rahad do", "control"),
        ("open it", "follow_up"),
        ("send this", "follow_up"),
        ("do the same", "follow_up"),
        ("second result", "follow_up"),
        ("first one", "follow_up"),
        ("also open chrome", "follow_up"),
        ("and then close it", "follow_up"),
        ("after that tell me", "follow_up"),
        ("open chrome", "new_task"),
        ("find papa", "new_task"),
        ("what is the battery", "new_task"),
        ("", "new_task"),
    ]
    for text, expected in cases:
        got = task_engine.classify_command(text)
        check(f"1 classify {text!r} -> {expected}", got == expected, f"got {got}")


def test_chain() -> None:
    key = session(2)
    eng = task_engine.engine
    first = eng.chain(key, "open it", "c1")
    check("2 chain ok", first.get("ok") is True and first.get("position") == 1, str(first))
    check("2 chain marked", eng.queue(key)[0].get("chain") is True, str(eng.queue(key)))
    dup = eng.chain(key, "open it!", "c2")
    check("2 chain dedupe text", dup.get("reason") == "duplicate_recent", str(dup))
    dup_id = eng.chain(key, "open it", "c1")
    check("2 chain dedupe id", dup_id.get("reason") == "duplicate_request_id", str(dup_id))
    for i in range(19):
        eng.chain(key, f"chain {i}")
    full = eng.chain(key, "one more")
    check("2 chain queue_full", full.get("reason") == "queue_full", str(full))
    popped = eng.next_chained(key)
    check("2 next_chained fifo", popped is not None and popped["message"] == "open it", str(popped))
    check("2 next_chained shrinks", len(eng.queue(key)) == 19, str(len(eng.queue(key))))
    eng.drain(key)
    check("2 next_chained empty", eng.next_chained(key) is None)
    check("2 chain after drain", eng.chain(key, "open it").get("ok") is True)
    eng.drain(key)


async def test_enqueue_route() -> None:
    try:
        import app
    except Exception as exc:  # pragma: no cover - import guard
        check("3 app importable", False, f"{type(exc).__name__}: {exc}")
        return
    check("3 app importable", True)
    key = session(3)
    eng = task_engine.engine
    new = await app._enqueue_route(key, "find papa", "e1")
    check("3 new_task classification", new.get("classification") == "new_task", str(new))
    check("3 new_task queued", new.get("ok") is True and new.get("position") == 1, str(new))
    eng.drain(key)
    task = eng.create(key, "active")
    follow = await app._enqueue_route(key, "open it", "e2")
    check("3 follow_up classification", follow.get("classification") == "follow_up", str(follow))
    check("3 follow_up chained", eng.queue(key)[0].get("chain") is True, str(eng.queue(key)))
    eng.drain(key)
    control = await app._enqueue_route(key, "pause", "e3")
    check("3 control classification", control.get("classification") == "control", str(control))
    check("3 control paused", control.get("action", {}).get("status") == "paused", str(control))
    check("3 control ok", control.get("ok") is True, str(control))
    resumed = await app._enqueue_route(key, "resume", "e4")
    check("3 control resume", resumed.get("action", {}).get("ok") is True, str(resumed))
    cancelled = await app._enqueue_route(key, "cancel", "e5")
    check("3 control cancel", cancelled.get("action", {}).get("status") == "cancelled", str(cancelled))
    check("3 task cancelled", task.status == "cancelled", task.status)
    check("3 max chained bound", app.MAX_CHAINED == 5, str(app.MAX_CHAINED))


def test_settings_pages() -> None:
    from pcwin import settings_nav

    pages = settings_nav.PAGES
    check("4 pages non-empty", len(pages) >= 11, str(len(pages)))
    check(
        "4 every uri is ms-settings",
        all(uri.startswith("ms-settings:") for uri in pages.values()),
        str(pages),
    )
    for key in ("home", "display", "sound", "bluetooth", "network", "update", "power", "about", "apps"):
        check(f"4 page {key}", key in pages, str(sorted(pages)))
    check("4 home uri", pages["home"] == "ms-settings:", pages["home"])


def test_system_policy() -> None:
    sensitive = ("lock", "sleep", "restart", "shutdown", "wifi", "bluetooth")
    harmless = (
        "volume",
        "volume_set",
        "mute",
        "unmute",
        "brightness",
        "brightness_set",
        "taskmgr",
        "shutdown_cancel",
        "battery",
        "status",
    )
    for action in sensitive:
        category = policy.classify("pc_system", arguments={"action": action})
        check(
            f"5 pc_system {action} sensitive",
            category == policy.SENSITIVE_SIDE_EFFECT and policy.requires_approval(category),
            category,
        )
    for action in harmless:
        category = policy.classify("pc_system", arguments={"action": action})
        check(
            f"5 pc_system {action} harmless",
            category == policy.HARMLESS_REVERSIBLE and not policy.requires_approval(category),
            category,
        )
    unknown = policy.classify("pc_system", arguments={"action": "explode"})
    check("5 pc_system unknown sensitive", unknown == policy.SENSITIVE_SIDE_EFFECT, unknown)
    check(
        "5 pc_open_first harmless",
        policy.classify("pc_open_first") == policy.HARMLESS_REVERSIBLE,
        policy.classify("pc_open_first"),
    )
    check(
        "5 pc_settings harmless",
        policy.classify("pc_settings") == policy.HARMLESS_REVERSIBLE,
        policy.classify("pc_settings"),
    )


def test_resolve() -> None:
    from pcwin import apps

    saved = dict(apps.CACHE)
    try:
        apps.CACHE.clear()
        apps.CACHE.update(
            {
                "zzqone": {"kind": "shortcut", "target": "C:/x/one.lnk"},
                "zzqtwo": {"kind": "apppath", "target": "C:/x/two.exe"},
                "kyara packaged app": {"kind": "packaged", "target": "Vendor.Kyara_1!App"},
            }
        )
        ambiguous = apps.resolve("zzq")
        check("6 ambiguous prefix returns None", ambiguous is None, str(ambiguous))
        exact = apps.resolve("zzqone")
        check("6 exact shortcut wins", exact is not None and exact["kind"] == "shortcut", str(exact))
        packaged = apps.resolve("kyara packaged app")
        check(
            "6 packaged entry found",
            packaged is not None
            and packaged["kind"] == "packaged"
            and packaged["target"] == "Vendor.Kyara_1!App",
            str(packaged),
        )
        unique = apps.resolve("zzqtw")
        check("6 unique prefix resolves", unique is not None and unique["kind"] == "apppath", str(unique))
        check("6 launch callable", callable(apps.launch))
    finally:
        apps.CACHE.clear()
        apps.CACHE.update(saved)


def test_fastpath_sites() -> None:
    import fastpath

    check("7 abacus site", fastpath._SITES.get("abacus") == "https://abacus.ai", str(fastpath._SITES.get("abacus")))
    intent = fastpath._open_intent("youtube")
    check(
        "7 site opens app first",
        intent is not None and intent.tool == "pc_open_first",
        str(intent),
    )
    check(
        "7 site carries url",
        intent is not None and intent.arguments.get("url") == "https://www.youtube.com",
        str(intent.arguments if intent else None),
    )
    unknown = fastpath._open_intent("notepad")
    check(
        "7 unknown name stays pc_open_first",
        unknown is not None and unknown.tool == "pc_open_first",
        str(unknown),
    )


async def main() -> int:
    test_classify()
    test_chain()
    await test_enqueue_route()
    test_settings_pages()
    test_system_policy()
    test_resolve()
    test_fastpath_sites()
    print(f"task2: {CHECKS - FAILED}/{CHECKS} checks passed")
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
