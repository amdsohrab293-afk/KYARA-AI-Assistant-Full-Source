from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from cloudwin import doctor, files, remotes

NOT_COVERED = doctor.NOT_COVERED
CTX: dict[str, Any] = {"dry_run": False, "force": False, "json": False, "keep": False}
FORCE: dict[str, Any] = {"dry_run": False, "force": True, "json": False, "keep": False}
NAME = "kyara-gate"
REMOTE = f"{NAME}:"


def main() -> int:
    results: list[tuple[int, str, bool, str]] = []
    counter = {"value": 0}

    def check(label: str, condition: bool, detail: str) -> None:
        counter["value"] += 1
        results.append((counter["value"], label, condition, detail))

    folder = f"{REMOTE}kyara-gate"
    sample = Path(tempfile.gettempdir()) / "kyara-gate-sample.txt"
    sample.write_text("kyara gate sample\n", encoding="utf-8")
    try:
        created = remotes.create([NAME, "local"], CTX)
        check("remotes create local", bool(created.get("ok")), created.get("message", ""))

        listed = remotes.list_remotes([], CTX)
        names = [item["name"] for item in listed.get("remotes", [])]
        check(
            "remotes list",
            bool(listed.get("ok")) and NAME in names,
            f"{len(names)} remote(s), gate present={NAME in names}",
        )

        about = remotes.about([REMOTE], CTX)
        check(
            "remotes about local",
            bool(about.get("ok")) or "quota" in str(about.get("message", "")),
            about.get("message", ""),
        )

        made = files.mkdir([folder], CTX)
        check("files mkdir", bool(made.get("ok")), made.get("message", ""))

        copied = files.copy([str(sample), folder + "/"], CTX)
        check("files copy", bool(copied.get("ok")), copied.get("message", ""))

        entries = files.ls([folder], CTX)
        names = [item["name"] for item in entries.get("entries", [])]
        check(
            "files ls",
            bool(entries.get("ok")) and "kyara-gate-sample.txt" in names,
            f"{len(names)} entr(y/ies)",
        )

        read = files.cat([folder + "/kyara-gate-sample.txt"], CTX)
        check(
            "files cat",
            bool(read.get("ok")) and "kyara gate sample" in str(read.get("text", "")),
            repr(read.get("text"))[:60],
        )

        sized = files.size([folder], CTX)
        check(
            "files size",
            bool(sized.get("ok")) and int(sized.get("count") or 0) >= 1,
            f"count={sized.get('count')} bytes={sized.get('bytes')}",
        )

        guarded = files.delete([folder], CTX)
        check("files delete needs --force", guarded.get("ok") is False, guarded.get("message", ""))

        deleted = files.delete([folder], FORCE)
        check("files delete --force", bool(deleted.get("ok")), deleted.get("message", ""))

        purge_guard = files.purge([folder], CTX)
        check("files purge needs --force", purge_guard.get("ok") is False, purge_guard.get("message", ""))

        purged = files.purge([folder], FORCE)
        check("files purge --force", bool(purged.get("ok")), purged.get("message", ""))

        gone = files.ls([folder], CTX)
        check("files ls after purge", gone.get("ok") is False, gone.get("message", ""))

        remote_guard = remotes.delete([NAME], CTX)
        check(
            "remotes delete needs --force",
            remote_guard.get("ok") is False,
            remote_guard.get("message", ""),
        )
    finally:
        remotes.delete([NAME], FORCE)
        try:
            sample.unlink()
        except OSError:
            pass

    failures = [item for item in results if not item[2]]
    for number, label, passed, detail in results:
        print(f"[{number:02d}] {'PASS' if passed else 'FAIL'} {label}: {detail}")
    print("")
    print("NOT COVERED:")
    for item in NOT_COVERED:
        print(f"  - {item}")
    print("")
    print(f"{len(results) - len(failures)}/{len(results)} checks passed")
    if failures:
        print("failed: " + ", ".join(label for _number, label, passed, _detail in results if not passed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
