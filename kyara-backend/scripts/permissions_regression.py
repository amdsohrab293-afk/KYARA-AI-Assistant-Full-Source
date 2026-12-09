"""Autonomy-level regression: levels, overrides, audit, safety floors."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import permissions as P  # noqa: E402

_CHECKS: list[tuple[bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _CHECKS.append((bool(ok), name))
    print(("PASS" if ok else "FAIL"), name, detail)


def main() -> int:
    # level mapping
    check("read-only is level 1", P.decide("pc_battery")["level"] == 1)
    check("reversible is level 2", P.decide("pc_open_first")["level"] == 2)
    check("multi-step is level 3", P.decide("pc_task_run")["level"] == 3)
    check("sensitive is level 4", P.decide("pc_whatsapp_send")["level"] == 4)
    check("destructive is level 5", P.decide("pc_files_delete")["level"] == 5)

    # confirmation thresholds
    check("levels 1-3 automatic", not any(P.decide(t)["confirmation_required"] for t in ("pc_battery", "pc_open_first", "pc_task_run")))
    check("levels 4-5 confirm", all(P.decide(t)["confirmation_required"] for t in ("pc_whatsapp_send", "pc_files_delete")))

    # overrides
    P.clear_level("pc_open_first")
    check("baseline automatic", P.decide("pc_open_first")["automatic"] is True)
    P.set_level("pc_open_first", 4)
    check("override raises level", P.decide("pc_open_first")["level"] == 4 and P.decide("pc_open_first")["confirmation_required"] is True)
    P.clear_level("pc_open_first")
    check("override cleared", P.decide("pc_open_first")["level"] == 2)

    # safety floor
    check("critical cannot be lowered", P.set_level("pc_files_delete", 1)["ok"] is False)
    check("credential write always 5", P.decide("pc_cred_write")["level"] == 5)

    # invalid input
    check("bad level rejected", P.set_level("pc_battery", 9)["ok"] is False)
    check("empty tool rejected", P.set_level("", 2)["ok"] is False)

    # audit
    P.audit("pc_battery", P.decide("pc_battery"), "completed", "reg-1")
    tail = P.recent_audit(5)
    check("audit records outcome", any(e.get("request_id") == "reg-1" and e.get("outcome") == "completed" for e in tail))
    check("audit has no arguments", all("arguments" not in e for e in tail))

    # snapshot
    snap = P.snapshot()
    check("snapshot exposes levels", len(snap.get("levels") or {}) == 5)
    check("snapshot lists critical", "pc_files_delete" in snap.get("always_critical", []))

    failed = [c for c in _CHECKS if not c[0]]
    print(f"\npermissions: {len(_CHECKS) - len(failed)}/{len(_CHECKS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
