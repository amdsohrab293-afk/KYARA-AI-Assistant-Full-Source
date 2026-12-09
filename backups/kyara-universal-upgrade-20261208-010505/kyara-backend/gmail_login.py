"""Gmail login workflow: navigate, sign in, verify each step, pause on challenges.

Credentials come ONLY from Kyara's Windows Credential Manager store (credman,
entry "kyara-gmail"). Values never appear in results, logs or errors — every
output is masked. Google security challenges (OTP, CAPTCHA, passkey, 2FA) are
NEVER bypassed: the workflow stops and asks for human participation. Sessions
persist in the managed Edge CDP profile.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

from adapters import cdp, managed

_CRED_NAME = "kyara-gmail"
_CHALLENGE_TEXT = (
    "2-step verification",
    "2-step",
    "verify it's you",
    "verify its you",
    "confirm the notification",
    "enter the code",
    "unusual activity",
    "couldn't sign you in",
    "captcha",
    "passkey",
)


def _page_probe(page: cdp.Session) -> dict[str, Any]:
    """URL + title + short visible text of the current page (never logs values)."""
    def ev(expr: str) -> str:
        try:
            res = page.call("Runtime.evaluate", {"expression": expr, "returnByValue": True})
            return str(res.get("result", {}).get("value", "") or "")
        except Exception:
            return ""
    return {
        "url": ev("location.href"),
        "title": ev("document.title"),
        "text": ev("(document.body && document.body.innerText || '').slice(0, 3000)"),
    }


def _is_challenge(probe: dict[str, Any]) -> bool:
    url = probe.get("url", "")
    if "/challenge/" in url or "secondfactor" in url:
        return True
    low = (probe.get("text", "") + " " + probe.get("title", "")).lower()
    return any(marker in low for marker in _CHALLENGE_TEXT)


def _field_present(page: cdp.Session, selector: str) -> bool:
    try:
        res = page.call("Runtime.evaluate", {
            "expression": f"!!document.querySelector({json.dumps(selector)})",
            "returnByValue": True,
        })
        return bool(res.get("result", {}).get("value"))
    except Exception:
        return False


def _fill_and_submit(page: cdp.Session, selector: str, value: str, next_sel: str) -> bool:
    """Set the field's value natively and click Next — value never returned."""
    expr = (
        "(() => { const el = document.querySelector(%s);"
        " if (!el) return false;"
        " el.focus();"
        " const setter = Object.getOwnPropertyDescriptor(el.constructor.prototype, 'value').set;"
        " setter.call(el, %s);"
        " el.dispatchEvent(new Event('input', {bubbles: true}));"
        " const btn = document.querySelector(%s);"
        " if (btn) { btn.click(); }"
        " return true; })()"
        % (json.dumps(selector), json.dumps(value), json.dumps(next_sel))
    )
    try:
        res = page.call("Runtime.evaluate", {"expression": expr, "returnByValue": True})
        return bool(res.get("result", {}).get("value"))
    except Exception:
        return False


def _result(ok: bool, message: str, **extra: Any) -> dict[str, Any]:
    if extra.get("url"):
        extra["url"] = re.sub(r"\?.*", "?<masked>", str(extra["url"]))
    return {"ok": ok, "message": message, **extra}


def _load_cred() -> tuple[str, str] | None:
    try:
        import credman

        data = credman.handle("pc_cred_read", {"name": _CRED_NAME})
        item = (data.get("credential") or {}) if isinstance(data, dict) and data.get("ok") else {}
        user = str(item.get("username") or "")
        secret = str(item.get("secret") or "")
        if user and secret:
            return user, secret
    except Exception:
        pass
    return None


def _run_sync(timeout: float) -> dict[str, Any]:
    try:
        info, session = managed.session("edge")
        if session is None:
            return _result(False, "managed Edge could not be started")
        with session:
            created = session.new_tab(
                "https://accounts.google.com/ServiceLogin?continue=https://mail.google.com/mail/"
            )
            target_id = str(created.get("targetId") or "")
            page = cdp.page_session(target_id, int(info.get("port") or cdp.DEFAULT_PORT))
            # new_tab can leave the renderer on about:blank: nudge real navigation
            # until the sign-in host appears.
            for _nav in range(6):
                probe = _page_probe(page)
                if "accounts.google.com" in probe.get("url", ""):
                    break
                try:
                    page.call("Runtime.evaluate", {
                        "expression": "location.href='https://accounts.google.com/ServiceLogin?continue=https://mail.google.com/mail/'; true",
                        "returnByValue": True,
                    })
                except Exception:
                    pass
                time.sleep(1.5)
            deadline = time.monotonic() + timeout
            probe: dict[str, Any] = {}
            filled_email = filled_password = False
            while time.monotonic() < deadline:
                probe = _page_probe(page)
                url = probe.get("url", "")
                if "mail.google.com/mail" in url or ("myaccount.google.com" in url and "/branding" not in url):
                    return _result(
                        True,
                        "Gmail login verified: signed in and landed in the mailbox",
                        url=url,
                        email_filled=filled_email,
                        password_filled=filled_password,
                        already_signed_in=not (filled_email or filled_password),
                        persisted_profile=True,
                    )
                if _is_challenge(probe):
                    low = probe.get("text", "").lower()
                    if "captcha" in low:
                        kind = "CAPTCHA"
                    elif "passkey" in low:
                        kind = "passkey prompt"
                    elif "2-step" in low or "confirm the notification" in low:
                        kind = "2FA / 2-Step Verification"
                    else:
                        kind = "Google security challenge"
                    return _result(
                        False,
                        f"{kind} detected — I stopped and need your participation to continue. "
                        "I never bypass Google's security checks. Complete it in the opened Edge window, "
                        "then ask me to check the login again.",
                        step="challenge",
                        url=url,
                        needs_human=True,
                        email_filled=filled_email,
                        password_filled=filled_password,
                    )
                if "accounts.google.com" in url and _field_present(page, "input[type=email]") and not filled_email:
                    cred = _load_cred()
                    if cred is None:
                        return _result(
                            False,
                            f"no credential named {_CRED_NAME!r} in Kyara's secure store — store it once with "
                            "pc_cred_write (name: kyara-gmail, your Gmail address as username, an app password "
                            "as the secret) and ask me again. Nothing was typed.",
                            step="credential_missing",
                            needs_human=True,
                            url=url,
                        )
                    if not _fill_and_submit(page, "input[type=email]", cred[0], "#identifierNext"):
                        return _result(False, "could not fill the email field", step="email_fill", url=url)
                    filled_email = True
                    time.sleep(2.0)
                    continue
                if ("accounts.google.com" in url and _field_present(page, "input[type=password]")
                        and filled_email and not filled_password):
                    cred = _load_cred()
                    if cred is None:
                        return _result(False, "credential disappeared mid-flow", step="credential_missing", url=url)
                    if not _fill_and_submit(page, "input[type=password]", cred[1], "#passwordNext"):
                        return _result(False, "could not fill the password field", step="password_fill", url=url)
                    filled_password = True
                    time.sleep(2.5)
                    continue
                time.sleep(1.5)
            return _result(
                False,
                f"login did not complete within {timeout:.0f}s — last page: {probe.get('title', '') or 'unknown'}. "
                "Nothing was reported as success.",
                step="timeout",
                url=probe.get("url", ""),
                email_filled=filled_email,
                password_filled=filled_password,
                needs_human=True,
            )
    except Exception as exc:
        return _result(False, f"login workflow failed: {type(exc).__name__}", step="error")


def run(timeout: float = 60.0) -> dict[str, Any]:
    return _run_sync(timeout)
