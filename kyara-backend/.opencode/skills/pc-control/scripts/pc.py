from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from pcwin import apps, audio, capture, hardware, input as input_module, output, system, web
from pcwin.util import emit, fail

NOT_COVERED = [
    "brightness set on a desktop monitor (WMI class not exposed)",
    "media status is approximate: Windows exposes no reliable now-playing query here",
    "browser and yt actions need a Chrome-family window in the foreground",
    "notification delivery is dispatched but not visually confirmed",
    "speaker-test without --measure cannot prove sound was heard",
    "web and youtube open a browser but do not verify the page rendered",
    "no shutdown, restart, logout, sleep or file deletion verbs exist by design",
]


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
        return emit(fail("usage: pc.py <verb> [args] [--json] [--dry-run]"), as_json)
    verb = args[0].lower()
    rest = args[1:]
    table = {
        "doctor": system.doctor,
        "battery": system.battery,
        "volume": system.volume,
        "brightness": system.brightness,
        "ip": system.ip,
        "apps": system.apps,
        "app": apps.dispatch,
        "web": web.web,
        "youtube": web.youtube,
        "keys": input_module.keys,
        "type": input_module.type_verb,
        "browser": input_module.browser,
        "yt": input_module.yt,
        "media": input_module.media,
        "screenshot": capture.screenshot,
        "clipboard": capture.clipboard,
        "notify": output.notify,
        "say": output.say,
        "mic-test": hardware.mic_test,
        "speaker-test": hardware.speaker_test,
    }
    handler = table.get(verb)
    if handler is None:
        return emit(fail(f"unknown verb {verb!r}; known: {', '.join(sorted(table))}"), as_json)
    return emit(_run(handler, rest, ctx), as_json)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
