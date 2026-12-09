from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from gmailwin import auth, compose, doctor, messages

NOT_COVERED = doctor.NOT_COVERED
CTX: dict[str, Any] = {"dry_run": False, "force": False, "json": False}
FORCE: dict[str, Any] = {"dry_run": False, "force": True, "json": False}
DRY: dict[str, Any] = {"dry_run": True, "force": False, "json": False}


def main() -> int:
    results: list[tuple[int, str, bool, str]] = []
    counter = {"value": 0}

    def check(label: str, condition: bool, detail: str) -> None:
        counter["value"] += 1
        results.append((counter["value"], label, condition, detail))

    try:
        import googleapiclient  # noqa: F401

        check("google-api-client importable", True, "ok")
    except Exception as exc:
        check("google-api-client importable", False, f"{type(exc).__name__}")

    try:
        import google_auth_oauthlib  # noqa: F401

        check("oauthlib importable", True, "ok")
    except Exception as exc:
        check("oauthlib importable", False, f"{type(exc).__name__}")

    scopes = auth.SCOPES
    check(
        "minimum scopes are readonly + compose",
        scopes == [
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.compose",
        ],
        ", ".join(scopes),
    )

    status = auth.status([], CTX)
    check(
        "auth status reports pairing state",
        bool(status.get("ok")) and "paired" in status,
        f"paired={status.get('paired')}",
    )

    missing = auth.complete([], CTX)
    check("auth complete rejects empty input", missing.get("ok") is False, missing.get("message", ""))

    bad = auth.complete(["not-a-code"], CTX)
    check(
        "auth complete fails cleanly without a client secret",
        bad.get("ok") is False,
        bad.get("message", ""),
    )

    revoke_guard = auth.revoke([], CTX)
    check(
        "auth revoke needs --force",
        revoke_guard.get("ok") is False,
        revoke_guard.get("message", ""),
    )

    send_guard = compose.send(["--to", "a@b.c", "--subject", "s"], CTX)
    check("compose send needs --force", send_guard.get("ok") is False, send_guard.get("message", ""))

    draft_missing = compose.draft([], CTX)
    check("compose draft validates args", draft_missing.get("ok") is False, draft_missing.get("message", ""))

    read_missing = messages.read([], CTX)
    check("messages read validates args", read_missing.get("ok") is False, read_missing.get("message", ""))

    search_missing = messages.search([], CTX)
    check("messages search validates args", search_missing.get("ok") is False, search_missing.get("message", ""))

    listing = messages.list_messages([], CTX)
    check(
        "messages list fails cleanly when unpaired",
        listing.get("ok") is False,
        listing.get("message", ""),
    )

    report = doctor.doctor([], CTX)
    check(
        "doctor reports checks",
        isinstance(report.get("checks"), list) and len(report["checks"]) >= 5,
        f"{len(report.get('checks', []))} checks",
    )

    token_file = auth.token_path()
    check(
        "token path is outside the project tree",
        "kyara-backend" not in str(token_file),
        str(token_file),
    )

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
        print("failed: " + ", ".join(label for _n, label, passed, _d in results if not passed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
