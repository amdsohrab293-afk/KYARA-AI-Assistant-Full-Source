"""Windows Credential Manager integration — native, secure, no plaintext leaks.

Credentials live only in the operating system's secure store (advapi32
CredWrite/CredRead/CredDelete/CredEnumerate). Secrets are never returned in
tool results, never logged, and never included in LLM prompts: ``read``
reports the stored username and whether a secret exists; the secret itself
can only be consumed by other OS processes on the user's behalf. ``list``
reports names and usernames only.

Sensitive actions (write/delete/reveal) are marked as side effects and go
through the standard approval policy like any other protected action.
"""

from __future__ import annotations

import ctypes
import json
from ctypes import wintypes
from typing import Any

advapi32 = ctypes.WinDLL("advapi32")
kernel32 = ctypes.WinDLL("kernel32")

CRED_TYPE_GENERIC = 1
CRED_PERSIST_ENTERPRISE = 2
CRED_PERSIST_LOCAL_MACHINE = 1
MAX_NAME = 256

_ERROR_FORMAT = "credential operation failed (Windows error {code})"


class _CREDENTIAL(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


def _blob(secret: str) -> tuple[int, Any]:
    data = secret.encode("utf-16-le")
    buf = ctypes.create_string_buffer(data, len(data))
    return len(data), buf


def _prefix() -> str:
    return "Kyara:"


def full_name(name: str) -> str:
    base = str(name or "").strip()
    return f"{_prefix()}{base}" if base else _prefix()


def write(name: str, username: str, secret: str, comment: str = "") -> dict[str, Any]:
    """Store (or replace) a generic credential under the Kyara namespace."""
    base = str(name or "").strip()
    if not base or not str(username or "").strip() or not str(secret or ""):
        return {"ok": False, "error": "name, username and secret are all required"}
    if len(base) > MAX_NAME - len(_prefix()):
        return {"ok": False, "error": "credential name is too long"}
    target = full_name(base)
    size, buf = _blob(str(secret))
    cred = _CREDENTIAL()
    cred.Flags = 0
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = target
    cred.Comment = str(comment or "managed by Kyara")
    cred.CredentialBlobSize = size
    cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte))
    cred.Persist = CRED_PERSIST_ENTERPRISE
    cred.AttributeCount = 0
    cred.Attributes = None
    cred.TargetAlias = None
    cred.UserName = str(username)
    if not advapi32.CredWriteW(ctypes.byref(cred), 0):
        code = kernel32.GetLastError()
        return {"ok": False, "error": _ERROR_FORMAT.format(code=code)}
    return {"ok": True, "message": f"credential {base!r} stored in Windows Credential Manager", "name": base}


def read(name: str) -> dict[str, Any]:
    """Report a credential's existence and username — never its secret."""
    base = str(name or "").strip()
    if not base:
        return {"ok": False, "error": "a credential name is required"}
    target = full_name(base)
    flags = wintypes.DWORD(0)
    cred_ptr = ctypes.POINTER(_CREDENTIAL)()
    if not advapi32.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(cred_ptr)):
        code = kernel32.GetLastError()
        if code == 1168:  # ERROR_NOT_FOUND
            return {"ok": False, "error": f"no credential named {base!r} is stored", "not_found": True}
        return {"ok": False, "error": _ERROR_FORMAT.format(code=code)}
    try:
        cred = cred_ptr.contents
        username = str(cred.UserName or "")
        has_secret = cred.CredentialBlobSize > 0
        comment = str(cred.Comment or "")
    finally:
        advapi32.CredFree(cred_ptr)
    return {
        "ok": True,
        "name": base,
        "username": username,
        "has_secret": has_secret,
        "comment": comment,
        "message": (
            f"credential {base!r} exists (username {username!r}); "
            "the secret stays inside Windows Credential Manager and is not shown"
        ),
    }


def list_credentials() -> dict[str, Any]:
    """Enumerate Kyara-namespaced credential names and usernames only."""
    count = wintypes.DWORD(0)
    creds_ptr = ctypes.POINTER(ctypes.POINTER(_CREDENTIAL))()
    if not advapi32.CredEnumerateW(_prefix() + "*", 0, ctypes.byref(count), ctypes.byref(creds_ptr)):
        code = kernel32.GetLastError()
        if code == 1168:  # ERROR_NOT_FOUND == empty set
            return {"ok": True, "count": 0, "credentials": [], "message": "no Kyara credentials stored yet"}
        return {"ok": False, "error": _ERROR_FORMAT.format(code=code)}
    items: list[dict[str, Any]] = []
    try:
        for i in range(count.value):
            cred = creds_ptr[i].contents
            target = str(cred.TargetName or "")
            items.append(
                {
                    "name": target[len(_prefix()):] if target.startswith(_prefix()) else target,
                    "username": str(cred.UserName or ""),
                    "has_secret": cred.CredentialBlobSize > 0,
                }
            )
    finally:
        advapi32.CredFree(creds_ptr)
    return {"ok": True, "count": len(items), "credentials": items}


def delete(name: str) -> dict[str, Any]:
    """Remove a Kyara-namespaced credential from the secure store."""
    base = str(name or "").strip()
    if not base:
        return {"ok": False, "error": "a credential name is required"}
    target = full_name(base)
    if not advapi32.CredDeleteW(target, CRED_TYPE_GENERIC, 0):
        code = kernel32.GetLastError()
        if code == 1168:  # ERROR_NOT_FOUND
            return {"ok": False, "error": f"no credential named {base!r} is stored", "not_found": True}
        return {"ok": False, "error": _ERROR_FORMAT.format(code=code)}
    return {"ok": True, "message": f"credential {base!r} deleted from Windows Credential Manager"}


# --- Tool plumbing --------------------------------------------------------

_SENSITIVE = "credential"


def handle(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Dispatch pc_cred_* tool calls; guarantees no secret in the result."""
    action = tool_name.replace("pc_cred_", "")
    args = arguments or {}
    try:
        if action == "write":
            result = write(
                args.get("name", ""),
                args.get("username", ""),
                args.get("secret", ""),
                args.get("comment", "") or "",
            )
        elif action == "read":
            result = read(args.get("name", ""))
        elif action == "list":
            result = list_credentials()
        elif action == "delete":
            result = delete(args.get("name", ""))
        else:
            result = {"ok": False, "error": f"unknown credential action {action!r}"}
    except Exception as exc:  # defensive: never leak raw exception text with secrets
        result = {"ok": False, "error": f"{type(exc).__name__}: credential operation failed"}
    return _scrub(result)


def _scrub(result: dict[str, Any]) -> dict[str, Any]:
    """Remove any accidental secret-shaped keys before the result leaves."""
    forbidden = {"secret", "password", "token", "blob", "credentialblob"}
    if isinstance(result, dict):
        return {k: v for k, v in result.items() if k.lower() not in forbidden}
    return result


CREDS_TOOLS = (
    (
        "pc_cred_write",
        "Store a credential (name, username, secret) in Windows Credential Manager under the Kyara namespace. The secret never appears in chat or logs.",
        _SENSITIVE,
        {
            "name": {"type": "string", "description": "Short credential name, e.g. 'gmail-personal'."},
            "username": {"type": "string", "description": "Account username or email."},
            "secret": {"type": "string", "description": "The secret to store."},
            "comment": {"type": "string", "description": "Optional note."},
        },
        ["name", "username", "secret"],
    ),
    (
        "pc_cred_read",
        "Check a stored credential: reports the username and whether a secret exists. The secret itself is never shown.",
        "",
        {"name": {"type": "string", "description": "Credential name."}},
        ["name"],
    ),
    (
        "pc_cred_list",
        "List stored Kyara credential names and usernames (no secrets).",
        "",
        {},
        None,
    ),
    (
        "pc_cred_delete",
        "Delete a credential from Windows Credential Manager (requires approval).",
        _SENSITIVE,
        {"name": {"type": "string", "description": "Credential name."}},
        ["name"],
    ),
)

if __name__ == "__main__":
    print(json.dumps(list_credentials(), ensure_ascii=False))
