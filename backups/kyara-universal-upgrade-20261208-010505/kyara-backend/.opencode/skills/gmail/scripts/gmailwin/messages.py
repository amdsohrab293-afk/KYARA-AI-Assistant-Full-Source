from __future__ import annotations

import base64
from typing import Any

from . import auth
from .util import fail, ok

DEFAULT_LIMIT = 10


def _header(payload: dict[str, Any], name: str) -> str:
    for item in payload.get("headers", []) or []:
        if str(item.get("name", "")).lower() == name.lower():
            return str(item.get("value", ""))
    return ""


def _walk(payload: dict[str, Any]) -> str:
    if not isinstance(payload, dict):
        return ""
    mime = str(payload.get("mimeType", ""))
    body = payload.get("body") or {}
    data = body.get("data")
    if data and mime == "text/plain":
        try:
            return base64.urlsafe_b64decode(data.encode("utf-8")).decode("utf-8", "replace")
        except Exception:
            return ""
    for part in payload.get("parts", []) or []:
        found = _walk(part)
        if found:
            return found
    if data and not payload.get("parts"):
        try:
            return base64.urlsafe_b64decode(data.encode("utf-8")).decode("utf-8", "replace")
        except Exception:
            return ""
    return ""


def _summary(service: Any, message_id: str) -> dict[str, Any]:
    full = (
        service.users()
        .messages()
        .get(userId="me", id=message_id, format="metadata", metadataHeaders=["From", "To", "Subject", "Date"])
        .execute()
    )
    payload = full.get("payload", {}) or {}
    return {
        "id": full.get("id"),
        "thread": full.get("threadId"),
        "from": _header(payload, "From"),
        "to": _header(payload, "To"),
        "subject": _header(payload, "Subject"),
        "date": _header(payload, "Date"),
        "snippet": full.get("snippet", ""),
        "labels": full.get("labelIds", []),
    }


def _query(args: list[str], ctx: dict[str, Any]) -> tuple[str, int]:
    query = ""
    limit = DEFAULT_LIMIT
    index = 0
    while index < len(args):
        if args[index] == "--query" and index + 1 < len(args):
            query = args[index + 1]
            index += 2
            continue
        if args[index] == "--limit" and index + 1 < len(args):
            try:
                limit = max(1, min(100, int(args[index + 1])))
            except ValueError:
                limit = DEFAULT_LIMIT
            index += 2
            continue
        index += 1
    return query, limit


def list_messages(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    query, limit = _query(args, ctx)
    try:
        service = auth.service()
    except FileNotFoundError as exc:
        return fail(str(exc))
    except PermissionError as exc:
        return fail(str(exc))
    except Exception as exc:
        return fail(f"gmail client failed: {type(exc).__name__}: {exc}")
    try:
        listing = (
            service.users()
            .messages()
            .list(userId="me", maxResults=limit, q=query or None)
            .execute()
        )
        rows = [_summary(service, item["id"]) for item in listing.get("messages", []) or []]
    except Exception as exc:
        return fail(f"gmail list failed: {type(exc).__name__}: {exc}")
    return ok(f"{len(rows)} message(s)", query=query, count=len(rows), messages=rows)


def search(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: messages search QUERY [--limit N]")
    query = args[0]
    rest = args[1:]
    _, limit = _query(rest, ctx)
    return list_messages(["--query", query, "--limit", str(limit)], ctx)


def read(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: messages read MESSAGE_ID")
    message_id = args[0]
    try:
        service = auth.service()
    except FileNotFoundError as exc:
        return fail(str(exc))
    except PermissionError as exc:
        return fail(str(exc))
    except Exception as exc:
        return fail(f"gmail client failed: {type(exc).__name__}: {exc}")
    try:
        full = service.users().messages().get(userId="me", id=message_id, format="full").execute()
    except Exception as exc:
        return fail(f"gmail read failed: {type(exc).__name__}: {exc}")
    payload = full.get("payload", {}) or {}
    body = _walk(payload)
    return ok(
        f"read {message_id}",
        id=full.get("id"),
        thread=full.get("threadId"),
        from_=_header(payload, "From"),
        to=_header(payload, "To"),
        subject=_header(payload, "Subject"),
        date=_header(payload, "Date"),
        labels=full.get("labelIds", []),
        body=body[:20000],
        truncated=len(body) > 20000,
    )


def dispatch(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: messages <list|search|read> [args]")
    verb = args[0].lower()
    table = {
        "list": list_messages,
        "search": search,
        "read": read,
    }
    handler = table.get(verb)
    if handler is None:
        return fail(f"unknown messages verb {verb!r}; known: {', '.join(sorted(table))}")
    return handler(args[1:], ctx)
