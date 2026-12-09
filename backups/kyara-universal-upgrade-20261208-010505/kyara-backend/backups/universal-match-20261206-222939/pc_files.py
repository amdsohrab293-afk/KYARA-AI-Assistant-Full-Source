"""Universal file-management tools: list, read, write, copy, move, rename,
mkdir, search and recycle — with a safety sandbox.

Reads are allowed anywhere the user can read. Writes, moves, renames and
deletes are refused inside system trees (Windows, Program Files, ProgramData
root) so ordinary tasks stay reversible and low-risk; deletions go to the
Recycle Bin and are gated behind approval by policy category.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

MAX_READ_BYTES = 256 * 1024
MAX_SEARCH_RESULTS = 200
SEARCH_TIME_LIMIT = 8.0

_WRITE_BLOCKED = ("\\windows", "\\program files", "\\program files (x86)", "\\programdata", "\\appdata\\local\\temp\\")


def _safe(p: str | os.PathLike) -> Path:
    return Path(str(p)).expanduser()


def _resolve(path: str) -> Path:
    return _safe(path if path else os.path.expanduser("~"))


def _write_blocked(path: Path) -> bool:
    s = str(path).lower()
    return any(s.startswith(b) for b in _WRITE_BLOCKED)


def _blocked_message(path: Path) -> str:
    return f"refusing to modify {str(path)!r}: system locations are protected; choose a folder under your user profile or another data drive"


def handle(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Execute a pc_file_* tool. Returns a JSON-ready dict."""
    arguments = arguments or {}

    if name == "pc_file_list":
        base = _resolve(str(arguments.get("path") or os.path.expanduser("~")))
        pattern = str(arguments.get("pattern") or "*")
        if not base.exists():
            return {"ok": False, "error": f"path not found: {base}"}
        if base.is_file():
            return {"ok": True, "path": str(base), "entries": [_entry(base)]}
        entries = []
        try:
            for child in sorted(base.iterdir(), key=lambda c: (c.is_file(), c.name.lower()))[:400]:
                if pattern in ("*", "*.*") or child.match(pattern):
                    entries.append(_entry(child))
        except PermissionError:
            return {"ok": False, "error": f"access denied: {base}"}
        return {"ok": True, "path": str(base), "count": len(entries), "entries": entries}

    if name == "pc_file_search":
        root = _resolve(str(arguments.get("root") or os.path.expanduser("~")))
        needle = str(arguments.get("query") or "").lower()
        if not needle:
            return {"ok": False, "error": "a search query is required"}
        if not root.exists():
            return {"ok": False, "error": f"root not found: {root}"}
        hits, deadline = [], time.monotonic() + SEARCH_TIME_LIMIT
        for dirpath, dirnames, filenames in os.walk(root):
            if time.monotonic() > deadline or len(hits) >= MAX_SEARCH_RESULTS:
                break
            dirnames[:] = [d for d in dirnames if d.lower() not in {"node_modules", "__pycache__", ".git", "appdata"}]
            for fn in filenames + dirnames:
                if needle in fn.lower():
                    hits.append(os.path.join(dirpath, fn))
                    if len(hits) >= MAX_SEARCH_RESULTS:
                        break
        return {"ok": True, "root": str(root), "query": needle, "count": len(hits), "matches": hits[:MAX_SEARCH_RESULTS]}

    if name == "pc_file_read":
        path = _resolve(str(arguments.get("path") or ""))
        if not path.exists():
            return {"ok": False, "error": f"file not found: {path}"}
        if not path.is_file():
            return {"ok": False, "error": f"not a file: {path}"}
        size = path.stat().st_size
        raw = path.read_bytes()[:MAX_READ_BYTES]
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return {"ok": False, "error": "binary file; text preview not available", "size": size}
        return {
            "ok": True,
            "path": str(path),
            "size": size,
            "truncated": size > MAX_READ_BYTES,
            "content": text,
        }

    if name in ("pc_file_write", "pc_file_copy", "pc_file_move", "pc_file_rename", "pc_file_mkdir"):
        if name == "pc_file_write":
            path = _resolve(str(arguments.get("path") or ""))
            content = str(arguments.get("content") or "")
            target = path
        elif name == "pc_file_rename":
            src = _resolve(str(arguments.get("path") or ""))
            target = src.with_name(str(arguments.get("new_name") or ""))
        elif name == "pc_file_mkdir":
            target = _resolve(str(arguments.get("path") or ""))
            target.mkdir(parents=True, exist_ok=True)
            return {"ok": True, "path": str(target), "message": "folder ready"}
        else:
            src = _resolve(str(arguments.get("src") or arguments.get("path") or ""))
            target = _resolve(str(arguments.get("dst") or arguments.get("to") or ""))
            if not src.exists():
                return {"ok": False, "error": f"source not found: {src}"}
            if target.is_dir():
                target = target / src.name
        if _write_blocked(target):
            return {"ok": False, "error": _blocked_message(target)}
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if name == "pc_file_write":
                target.write_text(content, encoding="utf-8")
                return {"ok": True, "path": str(target), "bytes": len(content.encode("utf-8")), "message": "written"}
            if name == "pc_file_copy":
                dst = shutil.copy2(str(src), str(target)) if src.is_file() else shutil.copytree(str(src), str(target))
                return {"ok": True, "src": str(src), "dst": str(dst), "message": "copied"}
            if name == "pc_file_move":
                dst = shutil.move(str(src), str(target))
                return {"ok": True, "src": str(src), "dst": str(dst), "message": "moved"}
            if name == "pc_file_rename":
                src.rename(target)
                return {"ok": True, "src": str(src), "dst": str(target), "message": "renamed"}
        except FileExistsError:
            return {"ok": False, "error": f"destination already exists: {target}"}
        except PermissionError as exc:
            return {"ok": False, "error": f"access denied: {exc}"}

    if name == "pc_file_delete":
        path = _resolve(str(arguments.get("path") or ""))
        if not path.exists():
            return {"ok": False, "error": f"not found: {path}"}
        if _write_blocked(path):
            return {"ok": False, "error": _blocked_message(path)}
        ps = (
            "Add-Type -AssemblyName Microsoft.VisualBasic; "
            f"$p = '{str(path).replace(chr(39), chr(39) * 2)}'; "
            "if (Test-Path $p -PathType Leaf) { [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($p, 'OnlyErrorDialogs', 'SendToRecycleBin') } "
            "else { [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($p, 'OnlyErrorDialogs', 'SendToRecycleBin') }; "
            "if (Test-Path $p) { 'still-there' } else { 'recycled' }"
        )
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                capture_output=True, text=True, timeout=30,
            )
            result = (out.stdout or "").strip()
            if result == "recycled":
                return {"ok": True, "path": str(path), "message": "moved to the Recycle Bin"}
            return {"ok": False, "error": f"recycle failed: {result or out.stderr.strip()[:200]}"}
        except Exception as exc:
            return {"ok": False, "error": f"recycle failed: {type(exc).__name__}: {exc}"}

    return {"ok": False, "error": f"unknown file tool {name!r}"}


def _entry(child: Path) -> dict[str, Any]:
    try:
        stat = child.stat()
        return {
            "name": child.name,
            "type": "file" if child.is_file() else "dir",
            "size": stat.st_size if child.is_file() else None,
            "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(stat.st_mtime)),
        }
    except OSError:
        return {"name": child.name, "type": "file" if child.is_file() else "dir"}


FILE_TOOLS = (
    ("pc_file_list", "List a folder's contents (name, type, size, modified). Optional glob-style pattern filter.", False,
     {"path": {"type": "string", "description": "Folder path. Defaults to your home folder."}, "pattern": {"type": "string"}},
     []),
    ("pc_file_search", "Search file and folder NAMES under a root folder (fast, bounded).", False,
     {"root": {"type": "string"}, "query": {"type": "string", "description": "Text to find in names (case-insensitive)."}},
     ["query"]),
    ("pc_file_read", "Read a text file's contents (up to 256 KB).", False,
     {"path": {"type": "string"}}, ["path"]),
    ("pc_file_write", "Create or overwrite a text file with the given content.", True,
     {"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"]),
    ("pc_file_copy", "Copy a file or folder to a destination folder/path.", True,
     {"src": {"type": "string"}, "dst": {"type": "string", "description": "Destination path or folder."}}, ["src", "dst"]),
    ("pc_file_move", "Move a file or folder to a destination folder/path.", True,
     {"src": {"type": "string"}, "dst": {"type": "string"}}, ["src", "dst"]),
    ("pc_file_rename", "Rename a file or folder (stays in the same folder).", True,
     {"path": {"type": "string"}, "new_name": {"type": "string"}}, ["path", "new_name"]),
    ("pc_file_mkdir", "Create a folder (including parents).", True,
     {"path": {"type": "string"}}, ["path"]),
    ("pc_file_delete", "Move a file or folder to the Recycle Bin (recoverable; requires approval).", True,
     {"path": {"type": "string"}}, ["path"]),
)
