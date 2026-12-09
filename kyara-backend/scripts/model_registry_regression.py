"""Stage 0 regression: data-driven model registry must be behaviour-identical.

Proves the four NVIDIA slots keep identical routing order, RPM window,
cooldown/circuit-breaker state and status shape after moving to
data/models.json, and that the registry holds no secret values.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import nvidia_router  # noqa: E402
from config import settings  # noqa: E402

_CHECKS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _CHECKS.append((bool(ok), name, detail))
    print(("PASS" if ok else "FAIL"), name, detail)


def main() -> int:
    entries = nvidia_router.load_registry()
    check("registry loads four slots", len(entries) == 4, f"n={len(entries)}")
    check(
        "registry ordered by priority",
        [int(e["priority"]) for e in entries] == [1, 2, 3, 4],
        str([e["priority"] for e in entries]),
    )

    expected = [
        settings.nvidia_model_1,
        settings.nvidia_model_2,
        settings.nvidia_model_3,
        settings.nvidia_model_4,
    ]
    check(
        "registry model ids match configuration",
        [e["model"] for e in entries] == expected,
        str([e["model"] for e in entries]),
    )

    # No secret values: every key field is a REFERENCE name, never a value.
    raw = nvidia_router.REGISTRY_PATH.read_text(encoding="utf-8")
    check("registry has no key_ref values", "key_ref" in raw and "nvapi-" not in raw.lower())
    check(
        "key refs are env var names",
        all(str(e.get("key_ref", "")).startswith("NVIDIA_API_KEY_") for e in entries),
        str([e.get("key_ref") for e in entries]),
    )
    check(
        "no long secret-like tokens in registry",
        not any(
            len(tok) > 40 and not tok.startswith(("http://", "https://"))
            for tok in raw.replace('"', " ").split()
        ),
    )

    router = nvidia_router.router
    slots = router.slots()
    check("router built four slots", len(slots) == 4, f"n={len(slots)}")
    check(
        "slot order and models identical",
        [(s.index, s.model_id) for s in slots] == list(zip([1, 2, 3, 4], expected)),
        str([(s.index, s.model_id) for s in slots]),
    )

    # Registry-driven build must equal the legacy positional build.
    legacy = []
    for index, (model_id, api_key) in enumerate(
        zip(expected, [settings.nvidia_key_1, settings.nvidia_key_2, settings.nvidia_key_3, settings.nvidia_key_4]),
        start=1,
    ):
        if model_id and api_key:
            legacy.append((index, model_id))
    check(
        "registry build == legacy build",
        [(s.index, s.model_id) for s in slots] == legacy,
        f"legacy={legacy}",
    )

    # Missing/invalid registry falls back to legacy, never to zero slots.
    check("missing registry returns empty", nvidia_router.load_registry(Path("nope.json")) == [])
    bad = Path("logs/_bad_registry.json")
    bad.write_text("{not json", encoding="utf-8")
    check("malformed registry returns empty", nvidia_router.load_registry(bad) == [])
    bad.unlink(missing_ok=True)

    # RPM window: identical per-slot accounting.
    slot = slots[0]
    now = time.time()
    rpm = settings.nvidia_rpm
    window = settings.nvidia_window
    slot.window.clear()
    slot.cooldown_until = 0.0
    slot.disabled = False
    for _ in range(rpm - 1):
        slot.record(now)
    check("below rpm limit is available", slot.available(now, window, rpm), f"in_window={len(slot.window)}")
    slot.record(now)
    check("at rpm limit is unavailable", not slot.available(now, window, rpm), f"in_window={len(slot.window)}")
    check("at rpm limit state DEGRADED", slot.state(now, window, rpm) == nvidia_router.DEGRADED)
    slot.window.clear()

    # Cooldown / circuit breaker: OPEN during cooldown, HALF_OPEN after.
    slot.cooldown_until = now + 30
    slot.consecutive_failures = 1
    check("cooldown blocks availability", not slot.available(now, window, rpm))
    check("cooldown state OPEN", slot.state(now, window, rpm) == nvidia_router.OPEN)
    later = now + 31
    check("after cooldown available again", slot.available(later, window, rpm))
    check("after cooldown HALF_OPEN", slot.state(later, window, rpm) == nvidia_router.HALF_OPEN)
    slot.cooldown_until = 0.0
    slot.consecutive_failures = 0

    # Status shape unchanged.
    status = router.status()
    required = {
        "priority", "model", "state", "in_window", "rpm_limit", "cooldown_s",
        "timeout_s", "disabled", "available", "attempts", "successes",
        "failures", "tool_support", "last_error", "sticky",
    }
    check("status exposes all fields", all(required <= set(row) for row in status), str(len(status)))
    check(
        "per-slot timeouts preserved",
        [row["timeout_s"] for row in status] == [router._timeout(s) for s in slots],
        str([row["timeout_s"] for row in status]),
    )
    check(
        "rpm limit preserved",
        all(row["rpm_limit"] == settings.nvidia_rpm for row in status),
        str([row["rpm_limit"] for row in status]),
    )

    failed = [c for c in _CHECKS if not c[0]]
    print(f"\n{len(_CHECKS) - len(failed)}/{len(_CHECKS)} registry checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
