from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Any

import tools

READ_ONLY = {
    "pc_battery",
    "pc_volume",
    "pc_brightness",
    "pc_ip",
    "pc_apps",
    "pc_screenshot",
    "pc_clipboard",
    "pc_doctor",
    "pc_os_version",
    "pc_explorer",
    "pc_win_list",
    "pc_win_read",
}


@dataclass(frozen=True)
class Intent:
    tool: str
    arguments: dict[str, Any]
    label: str


_SITES = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chat.openai.com",
    "maps": "https://maps.google.com",
    "whatsapp web": "https://web.whatsapp.com",
}

_FOLDERS = {
    "downloads": "downloads",
    "documents": "documents",
    "desktop": "desktop",
    "pictures": "pictures",
    "music": "music",
    "videos": "videos",
}

_READ_PATTERNS: tuple[tuple[re.Pattern[str], str, dict[str, Any], str], ...] = (
    (re.compile(r"\b(?:check|what(?:'s| is)?|show|tell me)\b.*\bbattery\b|\bbattery\b.*\b(?:level|status|percent)\b"), "pc_battery", {}, "battery"),
    (re.compile(r"\b(?:check|what(?:'s| is)?|show)\b.*\bvolume\b|\bvolume\b.*\blevel\b"), "pc_volume", {}, "volume"),
    (re.compile(r"\b(?:check|what(?:'s| is)?|show)\b.*\bbrightness\b"), "pc_brightness", {}, "brightness"),
    (re.compile(r"\b(?:check|what(?:'s| is)?|show)\b.*\b(?:ip|ip address)\b"), "pc_ip", {}, "ip"),
    (re.compile(r"\bwindows\b.*\bversion\b|\bversion\b.*\bwindows\b|\bos version\b"), "pc_os_version", {}, "windows version"),
    (re.compile(r"\b(?:take|grab|capture)\b.*\bscreenshot\b|\bscreenshot\b"), "pc_screenshot", {}, "screenshot"),
    (re.compile(r"\b(?:read|show|what(?:'s| is)?)\b.*\bclipboard\b"), "pc_clipboard", {}, "clipboard"),
    (re.compile(r"\b(?:list|show)\b.*\b(?:installed )?(?:apps|applications)\b"), "pc_apps", {}, "apps"),
)

_OPEN_RE = re.compile(r"^\s*(?:please\s+)?(?:open|launch|start|go to|goto)\s+(?:the\s+)?(.+?)\s*[.!]?\s*$", re.IGNORECASE)
_SET_VOLUME_RE = re.compile(r"^\s*(?:set|change|turn)\s+(?:the\s+)?volume\s+(?:to\s+)?(\d{1,3})\s*%?\s*[.!]?\s*$", re.IGNORECASE)
_MEDIA_RE = re.compile(r"^\s*(?:pause|resume|play|next|previous|skip)\b(?:\s+(?:the\s+)?(?:music|song|track|video|playback))?\s*[.!]?\s*$", re.IGNORECASE)

_WA_DRAFT_RE = re.compile(
    r"\b(?:write|type|prepare|draft|compose|likho|likh)\s+(.+?)\s+(?:to|for|ko)\s+([\w .'-]{1,40}?)\s*(?:on|in|par)?\s*(?:whatsapp|wa)?\s*[.!]?\s*$",
    re.IGNORECASE,
)
_WA_SEND_RE = re.compile(
    r"\b(?:send|bhejo|bhej)\s+(.+?)\s+(?:to|for|ko)\s+([\w .'-]{1,40}?)\s*(?:on|in|par)?\s*(?:whatsapp|wa)?\s*[.!]?\s*$",
    re.IGNORECASE,
)
_WA_MENTION = re.compile(r"\b(?:whatsapp|wa)\b", re.IGNORECASE)
_SCROLL_RE = re.compile(
    r"\bscroll\s+(?:a\s+little\s+|a\s+bit\s+|one\s+screen\s+|slowly\s+)?(down|up|more|further)?\b",
    re.IGNORECASE,
)
_SCROLL_STOP_RE = re.compile(r"\b(?:stop\s+scrolling|stop\s+scroll|ruko|bas)\b", re.IGNORECASE)

_YOUTUBE_RE = re.compile(r"\b(?:youtube|yt)\b", re.IGNORECASE)
_PLAY_RE = re.compile(r"\b(?:play|chalao|chala|bajao|baja|sunao)\b", re.IGNORECASE)
_SEARCH_RE = re.compile(r"\b(?:search|khojo|dhundo|find)\b", re.IGNORECASE)
_HINGLISH_PLAY = re.compile(r"\b(?:chalao|chala|bajao|baja|sunao)\b", re.IGNORECASE)
_VOLUME_PCT_RE = re.compile(
    r"\b(?:on|at|volume|vol)\s*(?:of\s*)?(\d{1,3})\s*%|\b(\d{1,3})\s*%\s*(?:volume|vol)\b",
    re.IGNORECASE,
)
_GENERIC_QUERY = {
    "",
    "song",
    "songs",
    "video",
    "videos",
    "music",
    "track",
    "first suitable result",
    "first result",
    "suitable result",
    "it",
    "something",
    "another song",
    "another one",
    "another",
    "next song",
    "same song",
    "that song",
    "this song",
}

_FOLLOWUP_PLAY = re.compile(
    r"^\s*(?:play|chalao|bajao)\s+(?:it|that|this|another(?:\s+(?:song|one))?|next(?:\s+song)?|same(?:\s+song)?)\s*[.!]?\s*$",
    re.IGNORECASE,
)
_FOLLOWUP_SEARCH = re.compile(
    r"^\s*(?:search|find|khojo|dhundo)\s+(?:it|that|this|another(?:\s+(?:song|one))?|next(?:\s+song)?|same(?:\s+song)?)\s*[.!]?\s*$",
    re.IGNORECASE,
)


def _followup_intent(text: str, ctx: dict[str, Any] | None) -> Intent | None:
    """Resolve 'play it' / 'search another one' against remembered context."""
    if not ctx:
        return None
    query = str(ctx.get("youtube_query") or "").strip()
    if not query:
        return None
    if _FOLLOWUP_PLAY.match(text):
        return Intent("pc_youtube_play", {"query": query}, f"play {query} again")
    if _FOLLOWUP_SEARCH.match(text):
        return Intent("pc_youtube_search", {"query": query}, f"search {query} again")
    return None


def _clean_query(raw: str) -> str:
    text = re.sub(r"\b(?:on|at|in)\s+(?:the\s+)?youtube\b", " ", raw, flags=re.IGNORECASE)
    text = re.sub(r"\byoutube\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(?:kholo|khol|open|launch|start)\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(?:aur|and|then|please|pls|kar\s+do|kardo|kar)\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(?:volume|vol)\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\bfor\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"^[\s,.;:!?-]+|[\s,.;:!?-]+$", "", text)
    text = re.sub(r"^(?:the|a|an)\s+", "", text, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip()


def _youtube_workflow(message: str) -> list[Intent] | None:
    """Recognise a YouTube play/search request as one workflow, not app opens."""
    text = _clean(message)
    if not text or len(text) > 160:
        return None
    if not _YOUTUBE_RE.search(text) and not _VOLUME_PCT_RE.search(text):
        bare_play = _PLAY_RE.search(text)
        if bare_play is None:
            return None
        candidate = _clean_query(text[bare_play.end() :])
        if candidate.lower() in _GENERIC_QUERY or len(candidate) < 2:
            return None
    level: int | None = None
    match = _VOLUME_PCT_RE.search(text)
    if match:
        level = max(0, min(100, int(match.group(1) or match.group(2))))
    body = _VOLUME_PCT_RE.sub(" ", text)
    play = _PLAY_RE.search(body)
    search = _SEARCH_RE.search(body)
    verb = play or search
    if verb is None:
        return None
    hinglish = _HINGLISH_PLAY.search(body)
    if hinglish is not None:
        query = _clean_query(body[: hinglish.start()])
    elif search is not None and play is not None and search.start() < play.start():
        query = _clean_query(body[search.end() : play.start()])
    else:
        query = _clean_query(body[verb.end() :])
    if query.lower() in _GENERIC_QUERY or len(query) < 2:
        return None
    search_only = search is not None and play is None
    tool = "pc_youtube_search" if search_only else "pc_youtube_play"
    verb_label = "search" if search_only else "play"
    intents = [Intent(tool, {"query": query}, f"{verb_label} {query} on youtube")]
    if level is not None:
        intents.append(Intent("pc_volume", {"args": ["set", str(level)]}, f"set volume {level}"))
    return intents


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


_ALIASES = {
    "calculator": "calc",
    "paint": "mspaint",
    "word": "winword",
    "excel": "excel",
    "powerpoint": "powerpnt",
    "notepad++": "notepad++",
    "file explorer": "explorer",
    "explorer": "explorer",
    "task manager": "taskmgr",
    "control panel": "control",
    "settings": "ms-settings:",
    "chrome": "chrome",
    "edge": "msedge",
    "firefox": "firefox",
    "spotify": "spotify",
    "vscode": "code",
    "vs code": "code",
}


_BROWSER_WORDS = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "brave": "brave",
    "brave browser": "brave",
    "edge": "edge",
    "microsoft edge": "edge",
}
_BROWSER_SUFFIX = re.compile(
    r"\s+(?:in|on|using|with|via)\s+(google chrome|brave browser|microsoft edge|chrome|brave|edge)\s*$",
    re.IGNORECASE,
)


def _open_intent(target: str) -> Intent | None:
    name = _clean(target)
    name = re.sub(r"[\s.!?,;:]+$", "", name)
    name = re.sub(r"\s+(?:together|also|too|as well)\s*$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"^(?:my|the)\s+", "", name)
    browser = ""
    suffix = _BROWSER_SUFFIX.search(name)
    if suffix:
        browser = _BROWSER_WORDS.get(suffix.group(1).lower(), "")
        name = name[: suffix.start()].strip()
    if not name or len(name) > 40:
        return None
    if name in _FOLDERS:
        return Intent("pc_explorer", {"args": ["open", _FOLDERS[name]]}, f"open {name}")
    if name in _SITES:
        args: dict[str, Any] = {"url": _SITES[name]}
        if browser:
            args["browser"] = browser
        return Intent("pc_open_url", args, f"open {name}")
    if name.startswith(("http://", "https://")) or re.fullmatch(r"[a-z0-9-]+\.(?:com|org|net|io|in|co)", name):
        url = name if name.startswith("http") else f"https://{name}"
        args = {"url": url}
        if browser:
            args["browser"] = browser
        return Intent("pc_open_url", args, f"open {name}")
    if re.search(r"\b(?:and|then)\b", name):
        return None
    resolved = _ALIASES.get(name, name)
    return Intent("pc_open_app", {"args": ["open", resolved]}, f"open {name}")


def _whatsapp_intent(text: str) -> Intent | None:
    """Draft and send are distinct: draft never sends, send needs approval."""
    draft = _WA_DRAFT_RE.search(text)
    if draft is not None:
        message = draft.group(1).strip(" ,.")
        contact = draft.group(2).strip(" ,.")
        if message and contact:
            return Intent(
                "pc_whatsapp_compose",
                {"contact": contact, "message": message},
                f"draft to {contact}",
            )
    send = _WA_SEND_RE.search(text)
    if send is not None:
        message = send.group(1).strip(" ,.")
        contact = send.group(2).strip(" ,.")
        if message and contact:
            return Intent(
                "pc_whatsapp_send",
                {"contact": contact, "message": message},
                f"send to {contact}",
            )
    return None


def _scroll_intent(text: str, ctx: dict[str, Any] | None) -> Intent | None:
    if _SCROLL_STOP_RE.search(text):
        return Intent("pc_scroll", {"title": "", "steps": 0}, "stop scrolling")
    match = _SCROLL_RE.search(text)
    if match is None:
        return None
    word = (match.group(1) or "down").lower()
    direction = "up" if word == "up" else "down"
    slow = bool(re.search(r"\bslow(?:ly)?\b", text))
    steps = 2 if slow else 4
    delay = 1.2 if slow else 0.5
    title = ""
    if ctx:
        title = str(ctx.get("window") or ctx.get("app") or "")
    if not title:
        return None
    return Intent(
        "pc_scroll",
        {"title": title, "direction": direction, "steps": steps, "delay": delay},
        f"scroll {direction}",
    )


def _single(message: str, ctx: dict[str, Any] | None = None) -> Intent | None:
    text = _clean(message)
    if not text:
        return None
    if _WA_MENTION.search(text) or _WA_DRAFT_RE.search(text) or _WA_SEND_RE.search(text):
        whatsapp = _whatsapp_intent(text)
        if whatsapp is not None:
            return whatsapp
    scroll = _scroll_intent(text, ctx)
    if scroll is not None:
        return scroll
    followup = _followup_intent(text, ctx)
    if followup is not None:
        return followup
    match = _SET_VOLUME_RE.match(text)
    if match:
        level = max(0, min(100, int(match.group(1))))
        return Intent("pc_volume", {"args": ["set", str(level)]}, f"set volume {level}")
    match = _OPEN_RE.match(text)
    if match:
        return _open_intent(match.group(1))
    if _MEDIA_RE.match(text):
        verb = text.split()[0]
        verb = {"skip": "next"}.get(verb, verb)
        return Intent("pc_media", {"args": [verb]}, f"media {verb}")
    bare = {
        "battery": ("pc_battery", "battery"),
        "volume": ("pc_volume", "volume"),
        "brightness": ("pc_brightness", "brightness"),
        "screenshot": ("pc_screenshot", "screenshot"),
        "clipboard": ("pc_clipboard", "clipboard"),
        "windows version": ("pc_os_version", "windows version"),
    }.get(text)
    if bare:
        return Intent(bare[0], {}, bare[1])
    for pattern, tool, arguments, label in _READ_PATTERNS:
        if pattern.search(text):
            return Intent(tool, dict(arguments), label)
    return None


def match(message: str, ctx: dict[str, Any] | None = None) -> list[Intent] | None:
    """Return a deterministic plan for obvious commands, else None.

    Only unambiguous, read-only or harmless-open intents qualify. Anything with
    a side effect that needs a target (send, delete, upload) is left to the model
    so approval and clarification still apply.
    """
    text = _clean(message)
    if not text or len(text) > 120:
        return None
    whatsapp = _whatsapp_intent(text)
    if whatsapp is not None:
        return [whatsapp]
    scroll = _scroll_intent(text, ctx)
    if scroll is not None:
        return [scroll]
    if re.search(r"\b(?:send|delete|remove|upload|share|post|buy|pay|email|draft|message)\b", text):
        return None
    youtube = _youtube_workflow(text)
    if youtube is not None:
        return youtube
    single = _single(text, ctx)
    parts = [p for p in re.split(r"\s+and\s+|\s*,\s*", text) if p.strip()]
    if len(parts) >= 2:
        intents: list[Intent] = []
        for part in parts:
            intent = _single(part, ctx)
            if intent is None or intent.tool not in READ_ONLY:
                intents = []
                break
            intents.append(intent)
        if intents:
            return intents
    if single is not None:
        return [single]
    return None


async def execute(intents: list[Intent]) -> dict[str, Any]:
    """Run a fast-path plan. Read-only intents run concurrently."""
    if all(i.tool in READ_ONLY for i in intents):
        results = await asyncio.gather(
            *[tools.execute(i.tool, i.arguments) for i in intents], return_exceptions=True
        )
    else:
        results = []
        for intent in intents:
            results.append(await tools.execute(intent.tool, intent.arguments))
    payload: list[dict[str, Any]] = []
    ok_all = True
    for intent, result in zip(intents, results):
        if isinstance(result, BaseException):
            ok_all = False
            payload.append({"label": intent.label, "ok": False, "content": str(result)[:200]})
            continue
        ok_all = ok_all and result.ok
        payload.append({"label": intent.label, "ok": result.ok, "content": result.content[:400]})
    return {"ok": ok_all, "results": payload, "tools": [i.tool for i in intents]}
