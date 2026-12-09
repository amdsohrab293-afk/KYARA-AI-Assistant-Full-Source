"""API Hub cap regression: hard minute/day/month limits, no paid upgrade."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api_hub_usage as U  # noqa: E402

_CHECKS: list[tuple[bool, str]] = []
NOW = 1767225600.0  # 2026-01-01T00:00:00Z


def check(name: str, ok: bool, detail: str = "") -> None:
    _CHECKS.append((bool(ok), name))
    print(("PASS" if ok else "FAIL"), name, detail)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "usage.json"

        minute_caps = {"requests_per_minute": 2, "requests_per_day": 100, "requests_per_month": 100}
        first = U.check_and_reserve("p", minute_caps, path=path, now=NOW)
        second = U.check_and_reserve("p", minute_caps, path=path, now=NOW)
        third = U.check_and_reserve("p", minute_caps, path=path, now=NOW)
        check("first reserve ok", first["ok"] is True)
        check("second reserve ok", second["ok"] is True)
        check("minute cap refuses third", third["ok"] is False and third["reason"] == "requests_per_minute_cap")
        check("refusal does not increment", U.usage("p", path=path, now=NOW)["requests_per_minute"] == 2)
        check("no upgrade path", third.get("upgrade_available") is False)
        check("next minute resets", U.check_and_reserve("p", minute_caps, path=path, now=NOW + 60)["ok"] is True)

        day_path = Path(tmp) / "day.json"
        day_caps = {"requests_per_minute": 100, "requests_per_day": 2, "requests_per_month": 100}
        U.check_and_reserve("d", day_caps, path=day_path, now=NOW)
        U.check_and_reserve("d", day_caps, path=day_path, now=NOW + 60)
        day_third = U.check_and_reserve("d", day_caps, path=day_path, now=NOW + 120)
        check("day cap refuses", day_third["ok"] is False and day_third["reason"] == "requests_per_day_cap")

        month_path = Path(tmp) / "month.json"
        month_caps = {"requests_per_minute": 100, "requests_per_day": 100, "requests_per_month": 2}
        U.check_and_reserve("m", month_caps, path=month_path, now=NOW)
        U.check_and_reserve("m", month_caps, path=month_path, now=NOW + 86400)
        month_third = U.check_and_reserve("m", month_caps, path=month_path, now=NOW + 172800)
        check("month cap refuses", month_third["ok"] is False and month_third["reason"] == "requests_per_month_cap")

        check("counters persist across reload", U.usage("m", path=month_path, now=NOW + 172800)["requests_per_month"] == 2)
        check("remaining reports zero at cap", U.remaining("m", month_caps, path=month_path, now=NOW + 172800)["requests_per_month"] == 0)

        iso_path = Path(tmp) / "iso.json"
        U.check_and_reserve("a", {"requests_per_minute": 5, "requests_per_day": 5, "requests_per_month": 5}, path=iso_path, now=NOW)
        U.check_and_reserve("b", {"requests_per_minute": 5, "requests_per_day": 5, "requests_per_month": 5}, path=iso_path, now=NOW)
        check("providers counted separately", U.usage("a", path=iso_path, now=NOW)["requests_per_minute"] == 1 and U.usage("b", path=iso_path, now=NOW)["requests_per_minute"] == 1)

        check("empty provider rejected", U.check_and_reserve("", minute_caps, path=path, now=NOW)["ok"] is False)
        U.reset("a", path=iso_path)
        check("reset clears one provider", U.usage("a", path=iso_path, now=NOW)["requests_per_minute"] == 0)

    failed = [c for c in _CHECKS if not c[0]]
    print(f"\napi_hub_caps: {len(_CHECKS) - len(failed)}/{len(_CHECKS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
