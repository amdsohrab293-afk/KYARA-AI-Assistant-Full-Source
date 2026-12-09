from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from .util import fail, ok

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
]
REDIRECT_PORT = 8765
REDIRECT_URI = f"http://localhost:{REDIRECT_PORT}/"
CREATE_NO_WINDOW = 0x08000000


def config_dir() -> Path:
    env = os.environ.get("KYARA_GMAIL_DIR", "").strip()
    if env:
        return Path(env).expanduser()
    appdata = os.environ.get("APPDATA", "").strip()
    base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return base / "kyara" / "gmail"


def token_path() -> Path:
    return config_dir() / "token.json"


def client_path() -> Path:
    env = os.environ.get("KYARA_GMAIL_CLIENT", "").strip()
    if env:
        return Path(env).expanduser()
    return config_dir() / "client_secret.json"


def _harden(path: Path) -> None:
    if os.name != "nt":
        try:
            path.chmod(0o600)
        except OSError:
            pass
        return
    user = os.environ.get("USERNAME", "").strip()
    if not user:
        return
    try:
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
            capture_output=True,
            timeout=30,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return


def save_token(data: dict[str, Any]) -> dict[str, Any]:
    target = token_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(target)
    _harden(target)
    return ok("token stored", path=str(target))


def load_token() -> dict[str, Any] | None:
    target = token_path()
    if not target.is_file():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    return data if isinstance(data, dict) else None


def _flow() -> Any:
    from google_auth_oauthlib.flow import Flow

    source = client_path()
    if not source.is_file():
        raise FileNotFoundError(
            f"no OAuth client at {source}; download client_secret.json from Google Cloud Console"
        )
    return Flow.from_client_secrets_file(str(source), scopes=SCOPES, redirect_uri=REDIRECT_URI)


def start(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    try:
        flow = _flow()
    except FileNotFoundError as exc:
        return fail(str(exc))
    except Exception as exc:
        return fail(f"could not build the OAuth flow: {type(exc).__name__}: {exc}")
    url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
    )
    return ok(
        "open the link, approve access, then paste the redirected URL back",
        link=url,
        state=state,
        redirect_uri=REDIRECT_URI,
        scopes=SCOPES,
    )


def _extract_code(raw: str) -> str:
    body = (raw or "").strip()
    if not body:
        return ""
    if "code=" in body:
        from urllib.parse import parse_qs, urlparse

        query = urlparse(body).query or body.split("?", 1)[-1]
        values = parse_qs(query).get("code")
        if values:
            return values[0]
    return body


def complete(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: auth complete CODE_OR_REDIRECT_URL")
    code = _extract_code(args[0])
    if not code:
        return fail("no authorization code found in that value")
    try:
        flow = _flow()
    except FileNotFoundError as exc:
        return fail(str(exc))
    except Exception as exc:
        return fail(f"could not build the OAuth flow: {type(exc).__name__}: {exc}")
    try:
        flow.fetch_token(code=code)
    except Exception as exc:
        return fail(f"Google rejected the code: {type(exc).__name__}: {exc}")
    credentials = flow.credentials
    payload = {
        "token": credentials.token,
        "refresh_token": credentials.refresh_token,
        "token_uri": credentials.token_uri,
        "client_id": credentials.client_id,
        "client_secret": credentials.client_secret,
        "scopes": list(credentials.scopes or SCOPES),
        "expiry": credentials.expiry.isoformat() if credentials.expiry else "",
    }
    stored = save_token(payload)
    if not stored.get("ok"):
        return stored
    return ok("gmail paired", path=stored.get("path"), scopes=payload["scopes"])


def credentials() -> Any:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    data = load_token()
    if data is None:
        raise FileNotFoundError("gmail is not paired; run: python scripts/gmail.py auth start")
    creds = Credentials(
        token=data.get("token"),
        refresh_token=data.get("refresh_token"),
        token_uri=data.get("token_uri") or "https://oauth2.googleapis.com/token",
        client_id=data.get("client_id"),
        client_secret=data.get("client_secret"),
        scopes=data.get("scopes") or SCOPES,
    )
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            data["token"] = creds.token
            data["expiry"] = creds.expiry.isoformat() if creds.expiry else ""
            save_token(data)
        else:
            raise PermissionError("the gmail token is invalid; re-pair with auth start")
    return creds


def service() -> Any:
    from googleapiclient.discovery import build

    return build("gmail", "v1", credentials=credentials(), cache_discovery=False)


def status(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    data = load_token()
    return ok(
        "paired" if data else "not paired",
        paired=data is not None,
        token=str(token_path()),
        token_exists=token_path().is_file(),
        client=str(client_path()),
        client_exists=client_path().is_file(),
        scopes=(data or {}).get("scopes", SCOPES),
        redirect_uri=REDIRECT_URI,
    )


def revoke(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    target = token_path()
    if not target.is_file():
        return fail("no stored token to revoke")
    if not ctx.get("force"):
        return fail("revoking the gmail token needs an explicit --force flag")
    try:
        target.unlink()
    except OSError as exc:
        return fail(f"could not delete the token: {exc}")
    return ok("token deleted", path=str(target))


def dispatch(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    if not args:
        return fail("usage: auth <start|complete|status|revoke> [args]")
    verb = args[0].lower()
    table = {
        "start": start,
        "complete": complete,
        "status": status,
        "revoke": revoke,
    }
    handler = table.get(verb)
    if handler is None:
        return fail(f"unknown auth verb {verb!r}; known: {', '.join(sorted(table))}")
    return handler(args[1:], ctx)
