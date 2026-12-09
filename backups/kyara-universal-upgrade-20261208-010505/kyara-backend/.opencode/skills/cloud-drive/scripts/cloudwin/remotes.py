from __future__ import annotations

import re
from typing import Any

from . import rclone
from .util import fail, ok, require_force

NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _types() -> dict[str, str]:
    path = rclone.config_path()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    found: dict[str, str] = {}
    current = ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].strip()
            continue
        if current and line.lower().startswith("type") and "=" in line:
            found[current] = line.partition("=")[2].strip()
    return found


def list_remotes(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    blocked = rclone.require_binary()
    if blocked:
        return blocked
    code, out, err = rclone.run(["listremotes"])
    if code != 0:
        return fail(rclone.map_error(err, code), stderr=err, code=code)
    types = _types()
    names = [line.strip().rstrip(":") for line in out.splitlines() if line.strip()]
    remotes = [{"name": name, "type": types.get(name, "unknown")} for name in names]
    return ok(
        f"{len(remotes)} remote(s)",
        remotes=remotes,
        config=str(rclone.config_path()),
        rclone=rclone.version(),
    )


def create(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if len(args) < 2:
        return fail("usage: remotes create NAME TYPE [key value ...]")
    name = args[0]
    kind = args[1]
    if name.endswith(":"):
        return fail("remote name must not end with a colon")
    if not NAME_RE.match(name):
        return fail("remote name may only contain letters, digits, underscore, dot and dash")
    extra = args[2:]
    if len(extra) % 2 != 0:
        return fail("extra config arguments must be key value pairs")
    blocked = rclone.require_binary()
    if blocked:
        return blocked
    command = ["config", "create", name, kind] + extra
    if ctx.get("dry_run"):
        return ok(f"would create remote {name}", remote=name, type=kind, command=command)
    code, out, err = rclone.run(command)
    if code != 0:
        return fail(rclone.map_error(err, code), stderr=err, code=code)
    return ok(f"created remote {name} ({kind})", remote=name, type=kind, output=out)


def delete(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: remotes delete NAME --force")
    name = args[0].rstrip(":")
    blocked = require_force(bool(ctx.get("force")), f"deleting remote {name}")
    if blocked:
        return blocked
    if not NAME_RE.match(name):
        return fail("remote name may only contain letters, digits, underscore, dot and dash")
    if ctx.get("dry_run"):
        return ok(f"would delete remote {name}", remote=name)
    code, out, err = rclone.run(["config", "delete", name])
    if code != 0:
        return fail(rclone.map_error(err, code), stderr=err, code=code)
    return ok(f"deleted remote {name}", remote=name, output=out)


def about(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: remotes about REMOTE:")
    remote = args[0] if args[0].endswith(":") else args[0] + ":"
    code, data, err = rclone.run_json(["about", remote, "--json"])
    if code != 0:
        lowered = (err or "").lower()
        if "not supported" in lowered or "doesn't support" in lowered or "does not support" in lowered:
            return fail("this backend does not report quota", remote=remote)
        return fail(rclone.map_error(err, code), stderr=err, code=code)
    if not data:
        return fail("this backend does not report quota", remote=remote)
    return ok(f"{remote} quota", remote=remote, quota=data)


def dispatch(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: remotes <list|create|delete|about> [args]")
    verb = args[0].lower()
    table = {
        "list": list_remotes,
        "create": create,
        "delete": delete,
        "about": about,
    }
    handler = table.get(verb)
    if handler is None:
        return fail(f"unknown remotes verb {verb!r}; known: {', '.join(sorted(table))}")
    return handler(args[1:], ctx)
