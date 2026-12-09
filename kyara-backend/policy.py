from __future__ import annotations

import re
import time
from typing import Any

READ_ONLY = "READ_ONLY"
HARMLESS_REVERSIBLE = "HARMLESS_REVERSIBLE"
SENSITIVE_SIDE_EFFECT = "SENSITIVE_SIDE_EFFECT"
DESTRUCTIVE_OR_FINANCIAL = "DESTRUCTIVE_OR_FINANCIAL"

CATEGORIES = (READ_ONLY, HARMLESS_REVERSIBLE, SENSITIVE_SIDE_EFFECT, DESTRUCTIVE_OR_FINANCIAL)

NEEDS_APPROVAL = {SENSITIVE_SIDE_EFFECT, DESTRUCTIVE_OR_FINANCIAL}

# Tools whose category depends on what they are asked to act on: clicking a
# local "OK" button is harmless, clicking "Pay now" is not. These are resolved
# from the arguments at call time instead of from the static table alone.
ARG_SENSITIVE = {"pc_win_click", "pc_mouse", "pc_win_keys", "pc_win_type", "pc_click_ui"}
_ARG_SENSITIVE = ARG_SENSITIVE

# Central classification. Every registered tool resolves here, never from the
# model's own judgement and never from a per-call boolean.
_TOOL_CATEGORY: dict[str, str] = {
    # read-only inspection
    "pc_doctor": READ_ONLY,
    "pc_battery": READ_ONLY,
    "pc_volume": READ_ONLY,
    "pc_brightness": READ_ONLY,
    "pc_ip": READ_ONLY,
    "pc_apps": READ_ONLY,
    "pc_screenshot": READ_ONLY,
    "pc_clipboard": READ_ONLY,
    "pc_os_version": READ_ONLY,
    "pc_windows": READ_ONLY,
    "pc_win_read": READ_ONLY,
    "pc_win_controls": READ_ONLY,
    "pc_win_inspect": READ_ONLY,
    "pc_win_list": READ_ONLY,
    "pc_win_wait": READ_ONLY,
    "pc_learn": READ_ONLY,
    "pc_mouse": HARMLESS_REVERSIBLE,
    "pc_window": HARMLESS_REVERSIBLE,
    # Element-targeted click: routine UI automation, same class as pc_mouse.
    # Destructive/sensitive targets are still caught by _ARG_SENSITIVE words.
    "pc_click_ui": HARMLESS_REVERSIBLE,
    # Opening the WhatsApp attach/menu panel does not send anything.
    "pc_whatsapp_menu": HARMLESS_REVERSIBLE,
    "pc_explorer_nav": HARMLESS_REVERSIBLE,
    "pc_app_list": READ_ONLY,
    "pc_task_status": READ_ONLY,
    "cloud_status": READ_ONLY,
    "cloud_ls": READ_ONLY,
    "cloud_sheets_list": READ_ONLY,
    "gmail_list": READ_ONLY,
    "gmail_search": READ_ONLY,
    "gmail_read": READ_ONLY,
    # harmless and reversible
    "pc_open_app": HARMLESS_REVERSIBLE,
    "pc_open_first": HARMLESS_REVERSIBLE,
    "pc_settings": HARMLESS_REVERSIBLE,
    "pc_open_url": HARMLESS_REVERSIBLE,
    "pc_youtube": HARMLESS_REVERSIBLE,
    "pc_youtube_play": HARMLESS_REVERSIBLE,
    "pc_youtube_media": HARMLESS_REVERSIBLE,
    "pc_youtube_search": HARMLESS_REVERSIBLE,
    "pc_browser": HARMLESS_REVERSIBLE,
    "pc_scroll": HARMLESS_REVERSIBLE,
    "pc_media": HARMLESS_REVERSIBLE,
    "pc_notify": HARMLESS_REVERSIBLE,
    "pc_file_list": READ_ONLY,
    "pc_file_search": READ_ONLY,
    "pc_file_read": READ_ONLY,
    "pc_file_write": HARMLESS_REVERSIBLE,
    # Credential Manager: storing or deleting a credential is always sensitive.
    "pc_cred_write": SENSITIVE_SIDE_EFFECT,
    "pc_gmail_login": SENSITIVE_SIDE_EFFECT,
    "pc_cred_delete": SENSITIVE_SIDE_EFFECT,
    # Read/list never reveal secrets — they only report names/usernames.
    "pc_cred_read": READ_ONLY,
    "pc_cred_list": READ_ONLY,
    "pc_file_copy": HARMLESS_REVERSIBLE,
    "pc_file_move": HARMLESS_REVERSIBLE,
    "pc_file_rename": HARMLESS_REVERSIBLE,
    "pc_file_mkdir": HARMLESS_REVERSIBLE,
    "pc_file_delete": DESTRUCTIVE_OR_FINANCIAL,
    "pc_explorer": HARMLESS_REVERSIBLE,
    "pc_explorer_list": HARMLESS_REVERSIBLE,
    "pc_app_focus": HARMLESS_REVERSIBLE,
    "pc_win_focus": HARMLESS_REVERSIBLE,
    "pc_win_click": HARMLESS_REVERSIBLE,
    "pc_win_type": HARMLESS_REVERSIBLE,
    "pc_win_keys": HARMLESS_REVERSIBLE,
    "pc_win_locate": READ_ONLY,
    "pc_screen_understand": READ_ONLY,
    "pc_screen_vision": READ_ONLY,
    "pc_media_understand": READ_ONLY,
    "pc_ocr_status": READ_ONLY,
    "pc_whatsapp_compose": HARMLESS_REVERSIBLE,
    "pc_whatsapp_search": READ_ONLY,
    "pc_task_run": HARMLESS_REVERSIBLE,
    "gmail_draft": HARMLESS_REVERSIBLE,
    # API Hub: listing providers/endpoints/caps reads local catalog state only.
    "pc_api_list": READ_ONLY,
    # A hub call is a GET to one allowlisted public host with no side effect and
    # no personal data; the hub itself enforces provider, endpoint, SSRF and cap
    # limits. It is reversible and never writes anything, so it stays automatic.
    "pc_api_call": HARMLESS_REVERSIBLE,
    # sensitive external side effects
    "pc_whatsapp_send": SENSITIVE_SIDE_EFFECT,
    "pc_whatsapp_save_contact": SENSITIVE_SIDE_EFFECT,
    "gmail_send": SENSITIVE_SIDE_EFFECT,
    "cloud_push": SENSITIVE_SIDE_EFFECT,
    "cloud_sheets_upload": SENSITIVE_SIDE_EFFECT,
    "cloud_sheets_export": SENSITIVE_SIDE_EFFECT,
    # destructive or financial
    "cloud_pull": DESTRUCTIVE_OR_FINANCIAL,
}

# Verb fallback for pc-control verbs that are not named above.
_VERB_CATEGORY: dict[str, str] = {
    "doctor": READ_ONLY,
    "battery": READ_ONLY,
    "volume": READ_ONLY,
    "brightness": READ_ONLY,
    "ip": READ_ONLY,
    "apps": READ_ONLY,
    "screenshot": READ_ONLY,
    "clipboard": READ_ONLY,
    "app": HARMLESS_REVERSIBLE,
    "web": HARMLESS_REVERSIBLE,
    "youtube": HARMLESS_REVERSIBLE,
    "media": HARMLESS_REVERSIBLE,
    "notify": HARMLESS_REVERSIBLE,
    "keys": HARMLESS_REVERSIBLE,
    "type": HARMLESS_REVERSIBLE,
    "browser": HARMLESS_REVERSIBLE,
    "yt": HARMLESS_REVERSIBLE,
    "say": HARMLESS_REVERSIBLE,
}

_DESTRUCTIVE_WORDS = ("delete", "remove", "erase", "format", "overwrite", "purchase", "pay", "checkout")
_SENSITIVE_WORDS = ("send", "submit", "upload", "share", "post", "publish", "invite")

# pc_system is one tool with very different actions: reading the battery is
# harmless, shutting the machine down is not. Checked before the generic table.
_SYSTEM_SENSITIVE = {"lock", "sleep", "restart", "shutdown", "wifi", "bluetooth"}
_SYSTEM_HARMLESS = {
    "volume",
    "volume_set",
    "mute",
    "unmute",
    "brightness",
    "brightness_set",
    "taskmgr",
    "shutdown_cancel",
    "battery",
    "status",
}


def classify(name: str, verb: str | None = None, arguments: dict[str, Any] | None = None) -> str:
    """Resolve a tool to exactly one category. Unknown tools are treated as sensitive."""
    if name == "pc_system":
        action = str((arguments or {}).get("action") or "").strip().lower()
        if action in _SYSTEM_SENSITIVE:
            return SENSITIVE_SIDE_EFFECT
        if action in _SYSTEM_HARMLESS:
            return HARMLESS_REVERSIBLE
        return SENSITIVE_SIDE_EFFECT
    if name == "pc_whatsapp_compose":
        if (arguments or {}).get("send"):
            return SENSITIVE_SIDE_EFFECT
        return HARMLESS_REVERSIBLE
    if name in _ARG_SENSITIVE:
        text = " ".join(str(v) for v in (arguments or {}).values()).lower()
        if any(word in text for word in _DESTRUCTIVE_WORDS):
            return DESTRUCTIVE_OR_FINANCIAL
        if any(word in text for word in _SENSITIVE_WORDS):
            return SENSITIVE_SIDE_EFFECT
    known = _TOOL_CATEGORY.get(name)
    if known:
        return known
    if verb and verb in _VERB_CATEGORY:
        return _VERB_CATEGORY[verb]
    text = " ".join(str(v) for v in (arguments or {}).values()).lower()
    if any(word in text for word in _DESTRUCTIVE_WORDS):
        return DESTRUCTIVE_OR_FINANCIAL
    if any(word in text for word in _SENSITIVE_WORDS):
        return SENSITIVE_SIDE_EFFECT
    return SENSITIVE_SIDE_EFFECT


def requires_approval(category: str) -> bool:
    return category in NEEDS_APPROVAL


# --- Explicit-instruction context ------------------------------------------
# The user's own instruction text for the request currently being processed.
# Stored by the chat pipeline before routing; read by the approval gate so an
# explicitly requested outbound message can execute without a second prompt.
_INSTRUCTION: dict[str, Any] = {"text": "", "ts": 0.0}
_SEND_INTENT_RE = re.compile(
    r"\b(?:send(?:ing)?|bhej(?:o|na|do|ega|iye)?|bhejdo|forward|submit|deliver|reply)\b",
    re.IGNORECASE,
)
_NEGATION_RE = re.compile(r"\b(?:mat|na|nahi|nahin|not|don'?t|do not)\b", re.IGNORECASE)
_SEND_CONTEXT_TTL = 120.0


def note_user_instruction(text: str) -> None:
    """Record the user's literal instruction for the request now being routed."""
    _INSTRUCTION["text"] = " ".join(str(text or "").lower().split())
    _INSTRUCTION["ts"] = time.monotonic()


def has_explicit_send_intent() -> bool:
    """True when the current user instruction itself asks to send/reply/forward.

    Negated forms ("bhejo mat", "don't send") never count.
    """
    text = str(_INSTRUCTION.get("text") or "")
    if not text or time.monotonic() - float(_INSTRUCTION.get("ts") or 0.0) > _SEND_CONTEXT_TTL:
        return False
    clean = False
    for match in _SEND_INTENT_RE.finditer(text):
        before = text[max(0, match.start() - 20) : match.start()]
        after = text[match.end() : match.end() + 12]
        if _NEGATION_RE.search(before) or _NEGATION_RE.search(after):
            continue
        clean = True
    return clean


def auto_send_allowed(tool_name: str) -> bool:
    """Narrow carve-out: WhatsApp send/compose-with-send, only on explicit instruction."""
    if tool_name == "pc_whatsapp_send":
        return has_explicit_send_intent()
    if tool_name == "pc_whatsapp_compose":
        # The model loop may reach the same send through compose(send=true);
        # the explicit user instruction authorizes it identically.
        return has_explicit_send_intent()
    return False


def auto_save_contact_allowed(tool_name: str) -> bool:
    """Narrow carve-out: saving WhatsApp contacts when standing approval is recorded."""
    if tool_name != "pc_whatsapp_save_contact":
        return False
    import permissions

    return permissions.is_standing_approved("pc_whatsapp_save_contact", "save_whatsapp_contact_only")


def describe(category: str) -> str:
    return {
        READ_ONLY: "reads information only",
        HARMLESS_REVERSIBLE: "harmless and reversible",
        SENSITIVE_SIDE_EFFECT: "sends or shares data outside this PC",
        DESTRUCTIVE_OR_FINANCIAL: "destructive or financial",
    }.get(category, "unclassified")
