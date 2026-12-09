from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from gmailwin import auth, compose, doctor, messages
from gmailwin.util import emit, fail

NOT_COVERED = doctor.NOT_COVERED


def _run(handler: Any, args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    try:
        return handler(args, ctx)
    except Exception as exc:
        return fail(f"{handler.__name__} raised {type(exc).__name__}: {exc}")


def main(argv: list[str]) -> int:
    args = list(argv)
    as_json = "--json" in args
    args = [item for item in args if item != "--json"]
    dry_run = "--dry-run" in args
    args = [item for item in args if item != "--dry-run"]
    force = "--force" in args
    args = [item for item in args if item != "--force"]
    ctx = {"dry_run": dry_run, "force": force, "json": as_json}
    if not args:
        return emit(fail("usage: gmail.py <verb> [args] [--json] [--dry-run] [--force]"), as_json)
    verb = args[0].lower()
    rest = args[1:]
    table = {
        "doctor": doctor.doctor,
        "auth": auth.dispatch,
        "messages": messages.dispatch,
        "compose": compose.dispatch,
    }
    handler = table.get(verb)
    if handler is None:
        return emit(fail(f"unknown verb {verb!r}; known: {', '.join(sorted(table))}"), as_json)
    return emit(_run(handler, rest, ctx), as_json)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
