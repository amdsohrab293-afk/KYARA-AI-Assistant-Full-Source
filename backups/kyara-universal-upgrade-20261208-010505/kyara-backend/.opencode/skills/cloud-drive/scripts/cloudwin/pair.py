from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from . import rclone
from .util import fail, ok

LINK_RE = re.compile(r"https?://127\.0\.0\.1:\d+/auth\?state=[A-Za-z0-9_-]+")
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
START_MARK = "Paste the following into your remote machine --->"
END_MARK = "<---End paste"
CREATE_NO_WINDOW = 0x08000000


def extract_token(text: str) -> str | None:
    if not text:
        return None
    start = text.find(START_MARK)
    if start < 0:
        return None
    body = text[start + len(START_MARK):]
    end = body.find(END_MARK)
    if end >= 0:
        body = body[:end]
    return _valid_token(body)


def _valid_token(text: str) -> str | None:
    candidate = (text or "").strip()
    if not candidate:
        return None
    try:
        data = json.loads(candidate)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or not data.get("access_token"):
        return None
    return candidate


def _terminate(proc: subprocess.Popen[bytes]) -> None:
    try:
        proc.kill()
    except OSError:
        return


def start(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    kind = args[0] if args else "drive"
    blocked = rclone.require_binary()
    if blocked:
        return blocked
    if ctx.get("dry_run"):
        return ok(f"would start rclone authorize {kind}", type=kind)
    binary = rclone.resolve_binary()
    command = [
        str(binary),
        "--config",
        str(rclone.config_path()),
        "authorize",
        kind,
        "--auth-no-open-browser",
    ]
    try:
        proc = subprocess.Popen(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except OSError as exc:
        return fail(f"rclone could not start: {exc}")
    timer = threading.Timer(20.0, _terminate, [proc])
    timer.start()
    link = ""
    try:
        while True:
            line = proc.stderr.readline() if proc.stderr is not None else b""
            if not line:
                break
            match = LINK_RE.search(line.decode("utf-8", "replace"))
            if match:
                link = match.group(0)
                break
    finally:
        timer.cancel()
    if not link:
        _terminate(proc)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        return fail("rclone authorize did not print a login link")
    if ctx.get("keep"):
        return ok("login link ready (process kept)", link=link, type=kind, pid=proc.pid, kept=True)
    _terminate(proc)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    return ok("login link ready (process stopped)", link=link, type=kind, pid=proc.pid, kept=False)


def complete(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: pair complete NAME [--token-file PATH] [--type drive]")
    name = args[0]
    if name.endswith(":") or not NAME_RE.match(name):
        return fail("remote name may only contain letters, digits, underscore, dot and dash")
    token_file = ""
    kind = "drive"
    rest = args[1:]
    index = 0
    while index < len(rest):
        if rest[index] == "--token-file" and index + 1 < len(rest):
            token_file = rest[index + 1]
            index += 2
            continue
        if rest[index] == "--type" and index + 1 < len(rest):
            kind = rest[index + 1]
            index += 2
            continue
        index += 1
    if token_file:
        try:
            raw = Path(token_file).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return fail(f"could not read token file: {exc}")
    else:
        raw = sys.stdin.read()
    token = extract_token(raw) or _valid_token(raw)
    if token is None:
        return fail("that does not look like an rclone token")
    blocked = rclone.require_binary()
    if blocked:
        return blocked
    if ctx.get("dry_run"):
        return ok(f"would pair remote {name}", remote=name, type=kind)
    code, out, err = rclone.run(["config", "create", name, kind, "token", token], timeout=120)
    if code != 0:
        return fail(rclone.map_error(err, code), remote=name, code=code)
    return ok(f"paired remote {name}", remote=name, type=kind, output=out)


def dispatch(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: pair <start|complete> [args]")
    verb = args[0].lower()
    table = {
        "start": start,
        "complete": complete,
    }
    handler = table.get(verb)
    if handler is None:
        return fail(f"unknown pair verb {verb!r}; known: {', '.join(sorted(table))}")
    return handler(args[1:], ctx)
