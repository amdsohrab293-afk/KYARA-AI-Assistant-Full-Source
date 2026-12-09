from __future__ import annotations

from typing import Any

from . import rclone
from .util import fail, ok, require_force

DEFAULT_MAX_BYTES = 65536


def ls(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: files ls REMOTE:PATH")
    target = args[0]
    code, data, err = rclone.run_json(["lsjson", target, "--max-depth", "1"])
    if code != 0:
        return fail(rclone.map_error(err, code), stderr=err, code=code)
    entries: list[dict[str, Any]] = []
    for item in data or []:
        entries.append(
            {
                "name": item.get("Name"),
                "path": item.get("Path"),
                "size": item.get("Size"),
                "is_dir": bool(item.get("IsDir")),
                "modified": item.get("ModTime"),
                "mime": item.get("MimeType"),
            }
        )
    return ok(f"{len(entries)} entr(y/ies) in {target}", path=target, entries=entries)


def mkdir(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: files mkdir REMOTE:PATH")
    target = args[0]
    if ctx.get("dry_run"):
        return ok(f"would create {target}", path=target)
    code, out, err = rclone.run(["mkdir", target])
    if code != 0:
        return fail(rclone.map_error(err, code), stderr=err, code=code)
    return ok(f"created {target}", path=target, output=out)


def copy(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if len(args) < 2:
        return fail("usage: files copy SOURCE DEST [extra rclone flags]")
    source = args[0]
    dest = args[1]
    extra = args[2:]
    if ctx.get("dry_run"):
        return ok(f"would copy {source} to {dest}", source=source, dest=dest)
    code, out, err = rclone.run(["copy", source, dest] + extra, timeout=600)
    if code != 0:
        return fail(rclone.map_error(err, code), stderr=err, code=code)
    return ok(f"copied {source} to {dest}", source=source, dest=dest, output=out)


def cat(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: files cat REMOTE:PATH [--max-bytes N]")
    target = args[0]
    limit = DEFAULT_MAX_BYTES
    rest = args[1:]
    index = 0
    while index < len(rest):
        if rest[index] == "--max-bytes" and index + 1 < len(rest):
            try:
                limit = max(1, int(rest[index + 1]))
            except ValueError:
                return fail("--max-bytes needs an integer")
            index += 2
            continue
        index += 1
    code, out, err = rclone.run(["cat", target], timeout=300)
    if code != 0:
        return fail(rclone.map_error(err, code), stderr=err, code=code)
    truncated = len(out) > limit
    text = out[:limit] if truncated else out
    return ok(
        f"read {len(text)} chars from {target}",
        path=target,
        text=text,
        truncated=truncated,
        max_bytes=limit,
        bytes=len(out),
    )


def size(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: files size REMOTE:PATH")
    target = args[0]
    code, data, err = rclone.run_json(["size", target, "--json"], timeout=300)
    if code != 0:
        return fail(rclone.map_error(err, code), stderr=err, code=code)
    count = int((data or {}).get("count") or 0)
    total = int((data or {}).get("bytes") or 0)
    return ok(f"{count} object(s), {total} bytes", path=target, count=count, bytes=total)


def delete(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: files delete REMOTE:PATH [--force]")
    target = args[0]
    code, data, err = rclone.run_json(["lsjson", target, "--stat"])
    if code != 0:
        return fail(rclone.map_error(err, code), stderr=err, code=code)
    is_dir = bool((data or {}).get("IsDir")) if isinstance(data, dict) else False
    if is_dir:
        blocked = require_force(bool(ctx.get("force")), f"deleting directory {target}")
        if blocked:
            return blocked
    if ctx.get("dry_run"):
        return ok(f"would delete {target}", path=target, is_dir=is_dir)
    code, out, err = rclone.run(["delete" if is_dir else "deletefile", target], timeout=600)
    if code != 0:
        return fail(rclone.map_error(err, code), stderr=err, code=code)
    return ok(f"deleted {target}", path=target, is_dir=is_dir, output=out)


def purge(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: files purge REMOTE:PATH --force")
    target = args[0]
    blocked = require_force(bool(ctx.get("force")), f"purging {target}")
    if blocked:
        return blocked
    if ctx.get("dry_run"):
        return ok(f"would purge {target}", path=target)
    code, out, err = rclone.run(["purge", target], timeout=600)
    if code != 0:
        return fail(rclone.map_error(err, code), stderr=err, code=code)
    return ok(f"purged {target}", path=target, output=out)


def dispatch(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: files <ls|mkdir|copy|cat|size|delete|purge> [args]")
    verb = args[0].lower()
    table = {
        "ls": ls,
        "mkdir": mkdir,
        "copy": copy,
        "cat": cat,
        "size": size,
        "delete": delete,
        "purge": purge,
    }
    handler = table.get(verb)
    if handler is None:
        return fail(f"unknown files verb {verb!r}; known: {', '.join(sorted(table))}")
    return handler(args[1:], ctx)
