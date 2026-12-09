from __future__ import annotations

import base64
from email.message import EmailMessage
from typing import Any

from . import auth
from .util import fail, ok


def _build(sender: str, to: str, subject: str, body: str, cc: str = "") -> str:
    message = EmailMessage()
    message["To"] = to
    message["From"] = sender
    message["Subject"] = subject
    if cc:
        message["Cc"] = cc
    message.set_content(body)
    return base64.urlsafe_b64encode(message.as_bytes()).decode("utf-8")


def _parse(args: list[str]) -> dict[str, str]:
    fields = {"to": "", "subject": "", "body": "", "cc": ""}
    index = 0
    while index < len(args):
        token = args[index]
        if token in {"--to", "--subject", "--body", "--cc"} and index + 1 < len(args):
            fields[token[2:]] = args[index + 1]
            index += 2
            continue
        index += 1
    return fields


def _profile(service: Any) -> str:
    profile = service.users().getProfile(userId="me").execute()
    return str(profile.get("emailAddress", ""))


def draft(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    fields = _parse(args)
    if not fields["to"] or not fields["subject"]:
        return fail("usage: compose draft --to ADDR --subject TEXT [--body TEXT] [--cc ADDR]")
    try:
        service = auth.service()
    except (FileNotFoundError, PermissionError) as exc:
        return fail(str(exc))
    except Exception as exc:
        return fail(f"gmail client failed: {type(exc).__name__}: {exc}")
    try:
        sender = _profile(service)
        raw = _build(sender, fields["to"], fields["subject"], fields["body"], fields["cc"])
        if ctx.get("dry_run"):
            return ok(
                "would create a draft",
                to=fields["to"],
                subject=fields["subject"],
                cc=fields["cc"],
                body_chars=len(fields["body"]),
            )
        created = (
            service.users()
            .drafts()
            .create(userId="me", body={"message": {"raw": raw}})
            .execute()
        )
    except Exception as exc:
        return fail(f"gmail draft failed: {type(exc).__name__}: {exc}")
    return ok(
        "draft created",
        draft_id=created.get("id"),
        message_id=(created.get("message") or {}).get("id"),
        to=fields["to"],
        subject=fields["subject"],
    )


def send(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    fields = _parse(args)
    if not fields["to"] or not fields["subject"]:
        return fail("usage: compose send --to ADDR --subject TEXT [--body TEXT] [--cc ADDR] --force")
    if not ctx.get("force"):
        return fail("sending email needs an explicit --force flag")
    try:
        service = auth.service()
    except (FileNotFoundError, PermissionError) as exc:
        return fail(str(exc))
    except Exception as exc:
        return fail(f"gmail client failed: {type(exc).__name__}: {exc}")
    try:
        sender = _profile(service)
        raw = _build(sender, fields["to"], fields["subject"], fields["body"], fields["cc"])
        if ctx.get("dry_run"):
            return ok(
                "would send an email",
                to=fields["to"],
                subject=fields["subject"],
                cc=fields["cc"],
                body_chars=len(fields["body"]),
            )
        sent = service.users().messages().send(userId="me", body={"raw": raw}).execute()
    except Exception as exc:
        return fail(f"gmail send failed: {type(exc).__name__}: {exc}")
    return ok(
        "email sent",
        message_id=sent.get("id"),
        thread=sent.get("threadId"),
        to=fields["to"],
        subject=fields["subject"],
    )


def dispatch(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: compose <draft|send> [args]")
    verb = args[0].lower()
    table = {
        "draft": draft,
        "send": send,
    }
    handler = table.get(verb)
    if handler is None:
        return fail(f"unknown compose verb {verb!r}; known: {', '.join(sorted(table))}")
    return handler(args[1:], ctx)
