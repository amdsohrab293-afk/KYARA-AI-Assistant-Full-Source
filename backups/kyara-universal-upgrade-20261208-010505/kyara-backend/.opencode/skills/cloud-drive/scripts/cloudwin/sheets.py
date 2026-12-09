from __future__ import annotations

from typing import Any

from . import rclone
from .util import fail, ok

SHEET_MIME = "application/vnd.google-apps.spreadsheet"
FORMATS = {"csv", "xlsx"}


def export(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if len(args) < 2:
        return fail("usage: sheets export REMOTE:SHEET DEST [--format csv|xlsx]")
    source = args[0]
    dest = args[1]
    fmt = "csv"
    rest = args[2:]
    index = 0
    while index < len(rest):
        if rest[index] == "--format" and index + 1 < len(rest):
            fmt = rest[index + 1].lower()
            index += 2
            continue
        index += 1
    if fmt not in FORMATS:
        return fail("--format must be csv or xlsx")
    if ctx.get("dry_run"):
        return ok(f"would export {source} as {fmt}", source=source, dest=dest, format=fmt)
    code, out, err = rclone.run(
        ["copy", source, dest, "--drive-export-formats", fmt],
        timeout=600,
    )
    if code != 0:
        return fail(rclone.map_error(err, code), stderr=err, code=code)
    return ok(f"exported {source} as {fmt}", source=source, dest=dest, format=fmt, output=out)


def upload(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if len(args) < 2:
        return fail("usage: sheets upload SOURCE REMOTE:DEST [--convert]")
    source = args[0]
    dest = args[1]
    convert = "--convert" in args[2:]
    command = ["copy", source, dest]
    if convert:
        command += ["--drive-import-formats", "csv,xlsx"]
    if ctx.get("dry_run"):
        return ok(f"would upload {source} to {dest}", source=source, dest=dest, convert=convert)
    code, out, err = rclone.run(command, timeout=600)
    if code != 0:
        return fail(rclone.map_error(err, code), stderr=err, code=code)
    return ok(f"uploaded {source} to {dest}", source=source, dest=dest, convert=convert, output=out)


def list_sheets(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: sheets list-sheets REMOTE:PATH")
    target = args[0]
    code, data, err = rclone.run_json(["lsjson", target, "--max-depth", "1"])
    if code != 0:
        return fail(rclone.map_error(err, code), stderr=err, code=code)
    sheets = [
        {
            "name": item.get("Name"),
            "path": item.get("Path"),
            "modified": item.get("ModTime"),
            "size": item.get("Size"),
        }
        for item in data or []
        if item.get("MimeType") == SHEET_MIME
    ]
    return ok(f"{len(sheets)} sheet(s) in {target}", path=target, sheets=sheets)


def dispatch(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: sheets <export|upload|list-sheets> [args]")
    verb = args[0].lower()
    table = {
        "export": export,
        "upload": upload,
        "list-sheets": list_sheets,
    }
    handler = table.get(verb)
    if handler is None:
        return fail(f"unknown sheets verb {verb!r}; known: {', '.join(sorted(table))}")
    return handler(args[1:], ctx)
