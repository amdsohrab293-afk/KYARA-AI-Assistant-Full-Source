from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from cloudwin import doctor, files, pair, remotes, sheets
from cloudwin.util import emit, fail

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
    keep = "--keep" in args
    args = [item for item in args if item != "--keep"]
    ctx = {"dry_run": dry_run, "force": force, "json": as_json, "keep": keep}
    if not args:
        return emit(fail("usage: cloud.py <verb> [args] [--json] [--dry-run] [--force]"), as_json)
    verb = args[0].lower()
    rest = args[1:]
    table = {
        "doctor": doctor.doctor,
        "remotes": remotes.dispatch,
        "files": files.dispatch,
        "pair": pair.dispatch,
        "sheets": sheets.dispatch,
    }
    handler = table.get(verb)
    if handler is None:
        return emit(fail(f"unknown verb {verb!r}; known: {', '.join(sorted(table))}"), as_json)
    return emit(_run(handler, rest, ctx), as_json)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
