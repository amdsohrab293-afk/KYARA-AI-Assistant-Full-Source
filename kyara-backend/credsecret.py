"""Read a credential's secret value for provider authentication.

``credman.read`` deliberately never returns the secret, which is right for
reporting. Provider adapters need the value itself, so this module reads the
blob directly from Windows Credential Manager using ``credman.full_name`` for
the namespace. Nothing here logs, prints or caches the value.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Any

import credman

_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_advapi32.CredReadW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.POINTER(ctypes.POINTER(credman._CREDENTIAL)),
]
_advapi32.CredReadW.restype = wintypes.BOOL
_advapi32.CredFree.argtypes = [ctypes.c_void_p]

CRED_TYPE_GENERIC = 1


def read_secret(name: str) -> dict[str, Any]:
    """Return {'ok': bool, 'secret': str} for a stored credential.

    The secret is returned to the caller only; it is never logged. Callers must
    pass it straight into an Authorization header and drop the reference.
    """
    base = str(name or "").strip()
    if not base:
        return {"ok": False, "secret": "", "error": "a credential name is required"}
    target = credman.full_name(base)
    ptr = ctypes.POINTER(credman._CREDENTIAL)()
    if not _advapi32.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(ptr)):
        code = ctypes.get_last_error()
        return {"ok": False, "secret": "", "error": f"credential read failed (code {code})"}
    try:
        cred = ptr.contents
        size = int(cred.CredentialBlobSize)
        if size <= 0:
            return {"ok": False, "secret": "", "error": "credential holds no secret"}
        raw = ctypes.string_at(cred.CredentialBlob, size)
        secret = raw.decode("utf-16-le", errors="ignore").strip()
    finally:
        _advapi32.CredFree(ptr)
    if not secret:
        return {"ok": False, "secret": "", "error": "credential secret is empty"}
    return {"ok": True, "secret": secret}
