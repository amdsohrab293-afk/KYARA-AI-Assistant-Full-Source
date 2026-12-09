from __future__ import annotations

from typing import Any

from . import auth
from .util import ok

NOT_COVERED = [
    "no attachment handling: attachments are not read or added",
    "no label, filter or settings management",
    "no thread-level reply chaining beyond the message id",
    "no HTML body authoring: drafts and sends are plain text",
    "sending requires an explicit --force flag",
]

REQUIRED_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
]


def _check(label: str, passed: bool, detail: str) -> dict[str, Any]:
    return {"name": label, "ok": passed, "detail": detail}


def doctor(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    try:
        import googleapiclient  # noqa: F401

        checks.append(_check("google-api-client", True, "googleapiclient importable"))
    except Exception as exc:
        checks.append(_check("google-api-client", False, f"missing: {type(exc).__name__}"))
    try:
        import google_auth_oauthlib  # noqa: F401

        checks.append(_check("oauthlib", True, "google_auth_oauthlib importable"))
    except Exception as exc:
        checks.append(_check("oauthlib", False, f"missing: {type(exc).__name__}"))
    client = auth.client_path()
    checks.append(
        _check(
            "oauth-client",
            client.is_file(),
            str(client) if client.is_file() else f"{client} missing; download client_secret.json",
        )
    )
    token = auth.token_path()
    checks.append(
        _check(
            "token",
            token.is_file(),
            str(token) if token.is_file() else f"{token} missing; run auth start",
        )
    )
    data = auth.load_token() or {}
    scopes = data.get("scopes") or []
    checks.append(
        _check(
            "scopes",
            all(scope in scopes for scope in REQUIRED_SCOPES) if scopes else False,
            ", ".join(scopes) if scopes else "no scopes recorded yet",
        )
    )
    live = False
    detail = "not attempted"
    if token.is_file():
        try:
            service = auth.service()
            profile = service.users().getProfile(userId="me").execute()
            live = True
            detail = f"authenticated as {profile.get('emailAddress', 'unknown')}"
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
    checks.append(_check("live-api", live, detail))
    failed = [item for item in checks if not item["ok"]]
    payload = ok(
        f"{len(checks) - len(failed)}/{len(checks)} checks passed",
        checks=checks,
        not_covered=NOT_COVERED,
        required_scopes=REQUIRED_SCOPES,
        redirect_uri=auth.REDIRECT_URI,
    )
    if failed:
        payload["ok"] = False
        payload["error"] = "failed: " + ", ".join(item["name"] for item in failed)
    return payload
