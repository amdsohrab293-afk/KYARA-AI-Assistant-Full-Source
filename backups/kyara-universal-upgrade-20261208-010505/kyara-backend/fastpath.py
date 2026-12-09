from __future__ import annotations

import asyncio
import json

import semantics
import random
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

_LAST_RULES: list[dict[str, Any]] = []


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
    "whatsapp": "https://web.whatsapp.com",
    "abacus": "https://abacus.ai",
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
    (re.compile(r"\b(?:read|describe|what(?:'s| is)?)\b.*\bscreen\b"), "pc_screen_understand", {"ocr": True}, "screen"),
    (re.compile(r"\b(?:take|grab|capture)\b.*\bscreenshot\b|\bscreenshot\b"), "pc_screenshot", {}, "screenshot"),
    (re.compile(r"\b(?:read|show|what(?:'s| is)?)\b.*\bclipboard\b"), "pc_clipboard", {}, "clipboard"),
    (re.compile(r"\b(?:list|show)\b.*\b(?:installed )?(?:apps|applications)\b"), "pc_apps", {}, "apps"),
)

_OPEN_RE = re.compile(r"^\s*(?:please\s+)?(?:open|launch|start|go to|goto)\s+(?:the\s+)?(.+?)\s*[.!]?\s*$", re.IGNORECASE)
_OPEN_HINGLISH_RE = re.compile(
    r"^\s*(?:please\s+)?(.+?)\s+(?:khol(?:o|iye|a)?(?:\s+(?:do|dijiye))?|khol\s+do|open\s+(?:karo|kijiye|kar\s*do)|launch\s+(?:karo|kijiye)|chalao|chalu\s+karo)\s*[.!]?\s*$",
    re.IGNORECASE,
)
_SET_VOLUME_RE = re.compile(r"^\s*(?:set|change|turn)\s+(?:the\s+)?volume\s+(?:to\s+)?(\d{1,3})\s*%?\s*[.!]?\s*$", re.IGNORECASE)
_MEDIA_RE = re.compile(r"^\s*(?:pause|resume|play|next|previous|skip)\b(?:\s+(?:the\s+)?(?:music|song|track|video|playback))?\s*[.!]?\s*$", re.IGNORECASE)

_WA_NAME_CLS = r"[\w\u0300-\u036F\u0900-\u097F .'-]"

_WA_DRAFT_RE = re.compile(
    r"\b(?:write|type|prepare|draft|compose|likho|likh)\s+(.+?)\s+(?:to|for|ko)\s+([\w\u0300-\u036F\u0900-\u097F .'-]{1,40}?)\s*(?:on|in|par)?\s*(?:whatsapp|wa)?\s*[.!]?\s*$",
    re.IGNORECASE,
)
# English canonical order: "Send a WhatsApp message to Rahul saying I will call him."
_WA_EN_SEND_RE = re.compile(
    r"^\s*send\s+(?:a\s+)?whatsapp\s+message\s+(?:to|for)\s+([\w\u0300-\u036F\u0900-\u097F .'-]{1,40}?)\s+(?:saying|that|:|\-)\s*(.+?)\s*[.!]?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_WA_SEND_RE = re.compile(
    r"\b(?:send|bhejo|bhej)\s+(.+?)\s+(?:to|for|ko)\s+([\w\u0300-\u036F\u0900-\u097F .'-]{1,40}?)\s*(?:on|in|par)?\s*(?:whatsapp|wa)?\s*[.!]?\s*$",
    re.IGNORECASE,
)
_WA_MENTION = re.compile(r"\b(?:whatsapp|wa)\b", re.IGNORECASE)
_SCROLL_RE = re.compile(
    r"\bscroll\s+(?:a\s+little\s+|a\s+bit\s+|one\s+screen\s+|slowly\s+)?(down|up|more|further)?\b",
    re.IGNORECASE,
)
_SCROLL_STOP_RE = re.compile(r"\b(?:stop\s+scrolling|stop\s+scroll|ruko|bas)\b", re.IGNORECASE)

# Windows Settings navigation: "open settings", then section follow-ups like
# "go to display" when a Settings page is the active context.
_SETTINGS_PAGES = {
    "system": "system",
    "display": "display",
    "sound": "sound",
    "audio": "sound",
    "bluetooth": "bluetooth",
    "network": "network",
    "internet": "network",
    "personalization": "personalization",
    "windows update": "update",
    "update": "update",
    "power": "power",
    "battery": "power",
    "about": "about",
    "apps": "apps",
}
_SETTINGS_OPEN_RE = re.compile(r"\b(?:open|start|show)\s+(?:windows\s+)?settings\b|\bsettings\s*$", re.IGNORECASE)
_SETTINGS_PAGE_RE = re.compile(
    r"\b(?:go to|open|show)\s+(?:the\s+)?(system|display|sound|audio|bluetooth(?: and devices)?|network(?: and internet)?|internet|personalization|windows update|update|power(?: and battery)?|battery|about|apps)\s*(?:settings|page|section)?\b",
    re.IGNORECASE,
)


def _settings_intent(text: str, ctx: dict[str, Any] | None) -> Intent | None:
    open_match = _SETTINGS_OPEN_RE.search(text)
    if open_match:
        return Intent("pc_settings", {"page": "home"}, "open settings")
    page_match = _SETTINGS_PAGE_RE.search(text)
    if page_match is None:
        return None
    if ctx is None or not ctx.get("settings_page"):
        return None
    page = _SETTINGS_PAGES.get((page_match.group(1) or "").strip().lower())
    if page is None:
        return None
    return Intent("pc_settings", {"page": page}, f"settings: {page}")

_YOUTUBE_RE = re.compile(r"\b(?:youtube|yt)\b", re.IGNORECASE)
_PLAY_RE = re.compile(r"\b(?:play|chalao|chala|bajao|baja|sunao)\b", re.IGNORECASE)
_SEARCH_RE = re.compile(r"\b(?:search|khojo|dhundo|find)\b", re.IGNORECASE)
_HINGLISH_PLAY = re.compile(r"\b(?:chalao|chala|bajao|baja|sunao|karo|kardo|krdo|karde|kar|do|dena|laga|lagao|shuru)\b", re.IGNORECASE)
_VOLUME_PCT_RE = re.compile(
    r"\b(?:on|at|volume|vol)\s*(?:of\s*)?(\d{1,3})\s*%|\b(\d{1,3})\s*%\s*(?:volume|vol)\b",
    re.IGNORECASE,
)
_GENERIC_QUERY = {
    "",
    "song",
    "songs",
    "a song",
    "the song",
    "any song",
    "koi song",
    "ek song",
    "video",
    "videos",
    "music",
    "gaana",
    "gana",
    "koi gaana",
    "ek gaana",
    "play",
    "search",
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


# --- Natural music requests -------------------------------------------------
# "Kyara apne man se mere liye koi mind relaxing song play karo" is a MOOD
# request, not a song title. Condense it to a real YouTube query and mark the
# choice as delegated so the picker plays its best match instead of asking.
_MUSIC_NOUNS = {"song", "songs", "music", "gaana", "gaane", "gana", "dhun", "instrumental", "playlist", "video"}
_MUSIC_MOODS = {
    "relaxing", "relax", "relaxation", "peaceful", "peace", "calm", "calming", "soothing",
    "sad", "romantic", "motivational", "motivation", "happy", "party", "dance", "sleep",
    "sleepy", "study", "focus", "lofi", "love", "breakup", "workout", "bhakti", "bhajan",
    "sukoon", "shant", "meditation", "stress", "relief", "mind", "achha", "accha",
    "badhiya", "old", "new", "hindi", "english", "punjabi",
}
_MUSIC_FILLER = {
    "apne", "man", "mann", "se", "mere", "liye", "koi", "mujhe", "chahiye", "please",
    "of", "your", "choice", "tumhari", "tumhara", "jo", "chaaho", "chahe",
    "something", "some", "any", "play", "chalao", "chalado", "bajao", "karo", "kardo",
    "kar", "do", "youtube", "par", "pe", "on", "for", "the", "a", "an", "my", "me",
    "kyara", "jarvis", "ek", "bhi",
}
_DELEGATE_RE = re.compile(
    r"\b(?:apne\s*man\s*se|apni\s*marzi\s*se|apni\s*pasand|your\s+choice|of\s+your\s+choice"
    r"|as\s+you\s+like|whatever\s+you|koi\s*bhi|anything\s+you)\b",
    re.IGNORECASE,
)


def _music_intent_query(query: str) -> tuple[str, bool]:
    """Condense a conversational music request into a real YouTube query.

    Returns ``(query, delegated)``. ``delegated`` means the user left the exact
    pick to Kyara ("apne man se", "your choice") — the caller must not ask which
    video to play and must not refuse on a low relevance score.
    """
    delegate = bool(_DELEGATE_RE.search(query))
    tokens = [t for t in re.findall(r"[a-z]+", query.lower())]
    if not tokens:
        return query, delegate
    moods = [t for t in tokens if t in _MUSIC_MOODS]
    nouns = [t for t in tokens if t in _MUSIC_NOUNS]
    rest = [t for t in tokens if t not in _MUSIC_FILLER and t not in _MUSIC_MOODS and t not in _MUSIC_NOUNS]
    # "Song/gaana" directly after a real title token is part of the name ("barsat
    # song"): move it out of the noun bucket so it survives into the query.
    if rest and nouns:
        last_title = tokens.index(rest[-1])
        noun_idx = next(i for i, t in enumerate(tokens) if t in nouns)
        if noun_idx == last_title + 1:
            rest.append(tokens[noun_idx])
            nouns = [n for n in nouns if n != tokens[noun_idx]]
    if rest:
        # A concrete song/video name survives the filler strip: keep it (plus any
        # mood qualifier the user typed next to it). "Song" is a noun, but when it
        # directly follows a real title token ("barsat song") it is part of the
        # name the user wants matched — keep it; a bare "song" stays out.
        joined = " ".join(rest + moods[:1]).strip()
        if not joined:
            joined = "music"
        return joined, delegate
    if moods or delegate:
        noun = nouns[0] if nouns else "music"
        if noun in {"song", "songs", "gaana", "gaane", "gana"}:
            noun = "songs"
        elif noun in {"instrumental", "playlist", "video"}:
            noun = "instrumental music" if noun == "instrumental" else noun
        else:
            noun = "music"
        condensed = " ".join(dict.fromkeys(moods + [noun])).strip() or ("music" if delegate else query)
        return condensed, True
    return query, False


_SEARCH_HINGLISH_RE = re.compile(
    r"^\s*(google|bing|duckduckgo)\s+(?:par|pe|mein|on)\s+(.+?)\s+"
    r"(?:(?:search|khojo|dhundo)\s+)?(?:karo|kar\s*do|kar)\s*[.!]?\s*$",
    re.IGNORECASE,
)
_SEARCH_EN_RE = re.compile(
    r"^\s*(?:search|google)\s+(?:for\s+)?(.+?)\s+(?:on|using)\s+(google|bing|duckduckgo)\s*[.!]?\s*$",
    re.IGNORECASE,
)
_TAB_NEXT_RE = re.compile(r"\b(?:next|agla|agli|aage\s+ka)\s+tab\b", re.IGNORECASE)
_TAB_PREV_RE = re.compile(r"\b(?:previous|prev|pichla|pichhla|peeche\s+ka)\s+tab\b", re.IGNORECASE)
_TAB_CLOSE_RE = re.compile(
    r"\b(?:close|band\s+karo|band\s+kar\s+do|band)\s+(?:the\s+)?(?:current\s+|this\s+)?tab\b"
    r"|\b(?:current|this)\s+tab\s+(?:band|close)\b"
    r"|\btab\s+(?:band\s+karo|band\s+kar\s+do|close\s+karo|close\s+kar\s+do|band)\b",
    re.IGNORECASE,
)
# Named-tab close: "Close the YouTube tab", "YouTube wala tab band karo",
# "ChatGPT wala tab close karo", "is tab ko close karo" (current tab).
_TAB_NAMED_CLOSE_RE = re.compile(
    r"\b(?:close|band\s+karo|band\s+kar\s+do|close\s+karo|close\s+kar\s+do)\s+(?:the\s+|this\s+|is\s+)?"
    r"(?:(?P<name>[\w\u0300-\u036F\u0900-\u097F .&'-]{2,30}?)\s*(?:wala|wali)?\s*)?tab\b"
    r"|\b(?P<name2>[\w\u0300-\u036F\u0900-\u097F .&'-]{2,30}?)\s*(?:wala|wali)?\s*tab\s*"
    r"(?:band\s+(?:karo|kar\s+do|kar)|close\s+(?:karo|kar\s+do|kar))\b"
    r"|\b(?:is|this|current)\s+tab\s+ko\s+(?:close|band)\s+(?:karo|kar\s+do|kar)\b",
    re.IGNORECASE,
)
# Explicit APPLICATION close: "close browser", "chrome band karo", "edge close karo".
_BROWSER_CLOSE_RE = re.compile(
    r"\b(?:browser|chrome|edge|brave)\s*(?:band\s+(?:karo|kar\s+do|kar)|close(?:\s+karo|\s+kar\s+do)?)\b"
    r"|\b(?:close|quit|exit|band\s+karo|band\s+kar\s+do)\s+(?:the\s+)?(?:browser|chrome|edge|brave)\b",
    re.IGNORECASE,
)
_REFRESH_RE = re.compile(
    r"\b(?:refresh|reload)\s+(?:the\s+)?page\b|\bpage\s+(?:refresh|reload)\b|\b(?:refresh|reload)\s+karo\b",
    re.IGNORECASE,
)
_SEEK_RE = re.compile(
    r"^\s*(\d{1,3})\s*(?:second|seconds|sec|secs|s)\s+"
    r"(aage|forward|peeche|back|backward)\s*(?:karo|kar\s*do|kar)?\s*[.!]?\s*$",
    re.IGNORECASE,
)
_BROWSER_PREFIX_RE = re.compile(
    r"^\s*(chrome|brave|edge)\s+(?:mein|me|par|pe)\s+(.+?)\s+"
    r"(?:kholo|khol\s+do|open|karo|kar\s+do)\s*[.!]?\s*$",
    re.IGNORECASE,
)


def _browser_intent(text: str, ctx: dict[str, Any] | None) -> Intent | None:
    """Browser, tab and seek commands in English, Hindi or Hinglish."""
    browser = str((ctx or {}).get("browser") or "chrome")

    match = _SEEK_RE.match(text)
    if match:
        amount = max(1, min(300, int(match.group(1))))
        forward = match.group(2).lower() in {"aage", "forward"}
        action = "forward" if forward else "back"
        return Intent(
            "pc_youtube_media",
            {"action": action, "value": amount, "browser": browser},
            f"{action} {amount}s",
        )

    match = _SEARCH_HINGLISH_RE.match(text)
    if match:
        engine = match.group(1).lower()
        query = match.group(2).strip()
        if query:
            return Intent(
                "pc_browser",
                {"action": "search", "browser": browser, "target": query, "engine": engine},
                f"search {engine} for {query}",
            )
    match = _SEARCH_EN_RE.match(text)
    if match:
        query = match.group(1).strip()
        engine = match.group(2).lower()
        if query:
            return Intent(
                "pc_browser",
                {"action": "search", "browser": browser, "target": query, "engine": engine},
                f"search {engine} for {query}",
            )

    if _TAB_NEXT_RE.search(text):
        return Intent("pc_browser", {"action": "next_tab", "browser": browser}, "next tab")
    if _TAB_PREV_RE.search(text):
        return Intent("pc_browser", {"action": "prev_tab", "browser": browser}, "previous tab")
    # "Close the YouTube tab" / "YouTube wala tab band karo": close ONLY the
    # matching tab by title/URL — never the window, never another tab.
    named = _TAB_NAMED_CLOSE_RE.search(text)
    if named:
        tab_name = (named.group("name") or named.group("name2") or "").strip()
        if tab_name:
            return Intent(
                "pc_browser",
                {"action": "close_tab", "browser": browser, "target": tab_name},
                f"close the {tab_name} tab",
            )
        # No name captured ("is tab ko close karo", "close the tab"): CURRENT tab.
        return Intent("pc_browser", {"action": "close_tab", "browser": browser}, "close current tab")
    if _TAB_CLOSE_RE.search(text):
        return Intent("pc_browser", {"action": "close_tab", "browser": browser}, "close current tab")
    # "Close browser" / "Chrome band karo" / "Edge close karo": EXPLICIT app close.
    if _BROWSER_CLOSE_RE.search(text):
        return Intent(
            "pc_system",
            {"args": ["window", "close", browser]},
            f"close the {browser} application",
        )
    if _REFRESH_RE.search(text):
        return Intent("pc_browser", {"action": "refresh", "browser": browser}, "refresh page")
    return None


def _browser_prefix_intent(text: str) -> Intent | None:
    """'Chrome mein YouTube kholo' -> open youtube in chrome."""
    match = _BROWSER_PREFIX_RE.match(text)
    if not match:
        return None
    browser = _BROWSER_WORDS.get(match.group(1).lower(), "")
    intent = _open_intent(match.group(2))
    if intent is None or not browser:
        return None
    arguments = dict(intent.arguments)
    arguments["browser"] = browser
    return Intent(intent.tool, arguments, f"{intent.label} in {browser}")


def _youtube_workflow(message: str) -> list[Intent] | None:
    """Recognise a YouTube play/search request as one workflow, not app opens."""
    text = _clean(message)
    if not text or len(text) > 160:
        return None
    _PREFILLED_DELEGATE = False
    if not _YOUTUBE_RE.search(text) and not _VOLUME_PCT_RE.search(text):
        bare_play = _PLAY_RE.search(text)
        if bare_play is None:
            return None
        # Hinglish is verb-final ("koi sad song chalao"): the request body can
        # sit BEFORE the verb, so take both sides of it.
        candidate = _clean_query(
            (text[: bare_play.start()] or "") + " " + (text[bare_play.end() :] or "")
        )
        candidate_condensed, candidate_delegated = _music_intent_query(candidate)
        if candidate_condensed and (candidate_delegated or (
            candidate_condensed.lower() not in _GENERIC_QUERY and len(candidate_condensed) >= 2
        )):
            text = _clean(f"play {candidate_condensed}")
            _PREFILLED_DELEGATE = candidate_delegated
        elif candidate_condensed.lower() in _GENERIC_QUERY or len(candidate_condensed) < 2:
            # No song named and no usable mood: saved default song, if one was
            # stored (explicitly named songs never reach this branch).
            try:
                import memory as _memory

                default_song = _memory.default_song()
            except Exception:
                default_song = ""
            if not default_song:
                if not candidate_delegated:
                    return None
                text = _clean("play relaxing music")
            else:
                text = _clean(f"play {default_song}")
        else:
            text = _clean(f"play {candidate_condensed}")
            _PREFILLED_DELEGATE = candidate_delegated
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
    delegate = bool(_DELEGATE_RE.search(text)) or _PREFILLED_DELEGATE
    query, delegated = _music_intent_query(query)
    delegate = delegate or delegated
    if not delegate and (query.lower() in _GENERIC_QUERY or len(query) < 2):
        # Fully generic ("play a song") with no mood info: saved default song,
        # if one was stored. Delegated mood queries keep their condensed query.
        try:
            import memory as _memory

            default_song = _memory.default_song()
        except Exception:
            default_song = ""
        if default_song:
            query = _clean_query(default_song)
        elif delegate:
            query = "relaxing music"
        else:
            return None
        if query.lower() in _GENERIC_QUERY or len(query) < 2:
            return None
    search_only = search is not None and play is None
    tool = "pc_youtube_search" if search_only else "pc_youtube_play"
    verb_label = "search" if search_only else "play"
    arguments: dict[str, Any] = {"query": query}
    if delegate and not search_only:
        arguments["delegate"] = True
    intents = [Intent(tool, arguments, f"{verb_label} {query} on youtube")]
    if level is not None:
        intents.append(Intent("pc_volume", {"args": ["set", str(level)]}, f"set volume {level}"))
    return intents


_WAKE_PREFIX_RE = re.compile(
    r"^\s*(?:(?:hey|hi|ok|okay|oye)\s+)?(?:kyara|jarvis|assistant)\s*[,:;.!-]*\s*",
    re.IGNORECASE,
)
_POLITE_PREFIX_RE = re.compile(
    r"^\s*(?:please|pls|kindly)\s+|^\s*(?:can|could|would|will)\s+you\s+(?:please\s+)?",
    re.IGNORECASE,
)


def _clean(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip().lower())
    for _ in range(3):
        stripped = _WAKE_PREFIX_RE.sub("", cleaned, count=1)
        stripped = _POLITE_PREFIX_RE.sub("", stripped, count=1)
        if stripped == cleaned:
            break
        cleaned = stripped.strip()
    return cleaned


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


def _desktop_intent(text: str) -> Intent | None:
    """Window state, app switching and active-window questions."""
    low = text.lower()
    if re.search(r"\b(?:kaunsi|kaun|which)\b.*\b(?:app|application|window)\b", low) or re.search(
        r"\bactive (?:app|application|window)\b", low
    ):
        return Intent("pc_window", {"action": "active"}, "active window")
    verb = re.search(r"\b(minimi[sz]e|maximi[sz]e|restore)\b", low)
    if verb:
        action = verb.group(1).lower()
        action = "minimize" if action.startswith("minim") else ("maximize" if action.startswith("maxim") else "restore")
        title = _window_target(low, verb)
        args: dict[str, Any] = {"action": action}
        if title:
            args["title"] = title
        return Intent("pc_window", args, f"{action} {title or 'active window'}")
    switch = re.search(
        r"^\s*(?:switch to|switch|focus)\s+(.+?)(?:\s+(?:par|pe|on|to))?\s*$", low
    ) or re.search(r"^\s*(.+?)\s+(?:par|pe)\s+switch\s*(?:karo|kar\s*do)?\s*[.!]?\s*$", low)
    if switch:
        name = re.sub(r"\s+(?:par|pe|on|to)$", "", switch.group(1)).strip()
        name = re.sub(r"\b(?:karo|kar\s*do|window)\b", "", name).strip()
        if name and len(name) <= 30:
            return Intent("pc_window", {"action": "switch", "title": name}, f"switch to {name}")
    return None


def _window_target(low: str, verb: re.Match[str]) -> str:
    """Window name from either side of the verb, else empty for the active window."""
    after = low[verb.end():]
    after = re.sub(r"^\s*(?:karo|kar\s*do|window|ko)\b", "", after).strip()
    after = re.sub(r"\b(?:karo|kar\s*do|window|ko)\b", "", after).strip()
    after = re.sub(r"[.!?]+$", "", after).strip()
    if after and len(after) <= 30 and after not in {"hai", "hain"}:
        return after
    before = low[: verb.start()]
    before = re.sub(r"\b(?:current|ye|is|this|the|mera|meri)\b", "", before).strip()
    before = re.sub(r"\b(?:window|ko)\b", "", before).strip()
    before = re.sub(r"[.!?]+$", "", before).strip()
    if before and len(before) <= 30:
        return before
    return ""


_KEYS_RE = re.compile(
    r"^\s*(?:press\s+)?((?:(?:ctrl|control|alt|shift|win|windows)\s*(?:\+| )\s*)*"
    r"(?:tab|enter|escape|esc|backspace|delete|del|space|up|down|left|right|home|end|"
    r"page\s*up|page\s*down|f\d{1,2}|[a-z0-9]))\s*(?:press\s*karo|press|dabao|daba\s*do)?\s*[.!]?\s*$",
    re.IGNORECASE,
)


def _keys_intent(text: str, ctx: dict[str, Any] | None) -> Intent | None:
    """'Alt Tab press karo' -> send the shortcut to the active window."""
    match = _KEYS_RE.match(text)
    if not match:
        return None
    combo = match.group(1).strip()
    if not combo or len(combo) > 24:
        return None
    if not re.search(
        r"\+|\b(?:tab|enter|escape|esc|backspace|delete|del|space|home|end)\b|"
        r"\b(?:ctrl|control|alt|shift|win|windows)\b",
        combo,
        re.I,
    ):
        return None
    title = str((ctx or {}).get("window") or "")
    args: dict[str, Any] = {"keys": combo}
    if title:
        args["title"] = title
    return Intent("pc_win_keys", args, f"press {combo}")


_TYPE_RE = re.compile(
    r"^\s*(?:in\s+)?(.+?)\s+(?:mein|me|me\s+type|par)\s+(.+?)\s+"
    r"(?:likho|likh\s+do|type\s+karo|type\s+kar\s+do|type)\s*[.!]?\s*$",
    re.IGNORECASE,
)


def _type_intent(text: str) -> Intent | None:
    """'Notepad mein Hello World likho' -> type into that window."""
    match = _TYPE_RE.match(text)
    if not match:
        return None
    title = match.group(1).strip()
    body = match.group(2).strip()
    if not title or not body or len(title) > 30 or len(body) > 200:
        return None
    return Intent("pc_win_type", {"title": title, "text": body}, f"type into {title}")


def _open_intent(target: str) -> Intent | None:
    name = _clean(target)
    name = re.sub(r"[\s.!?,;:]+$", "", name)
    name = re.sub(r"\s+(?:together|also|too|as well)\s*$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\s+(?:please|pls|now|abhi|turant|jaldi)\s*$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\s+for\s+me\s*$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\s+(?:folder|directory)\s*$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"^(?:my|the)\s+", "", name)
    browser = ""
    suffix = _BROWSER_SUFFIX.search(name)
    if suffix:
        browser = _BROWSER_WORDS.get(suffix.group(1).lower(), "")
        name = name[: suffix.start()].strip()
    if not name or len(name) > 40:
        return None
    if name in _BROWSER_GENERIC:
        args: dict[str, Any] = {"url": "https://www.google.com"}
        if browser:
            args["browser"] = browser
        return Intent("pc_open_url", args, f"open {name}")
    if name in _FOLDERS:
        return Intent("pc_explorer", {"args": ["open", _FOLDERS[name]]}, f"open {name}")
    if name in _SITES:
        args: dict[str, Any] = {"name": name, "url": _SITES[name]}
        if browser:
            args["browser"] = browser
        return Intent("pc_open_first", args, f"open {name}")
    if name.startswith(("http://", "https://")) or re.fullmatch(r"[a-z0-9-]+\.(?:com|org|net|io|in|co)", name):
        url = name if name.startswith("http") else f"https://{name}"
        args = {"url": url}
        if browser:
            args["browser"] = browser
        return Intent("pc_open_url", args, f"open {name}")
    if re.search(r"\b(?:and|then)\b", name):
        return None
    resolved = _ALIASES.get(name, name)
    return Intent("pc_open_first", {"name": resolved}, f"open {name}")


_WA_COMPOSITE_CONTACT_RE = re.compile(
    r"\b(?:whatsapp\s*(?:mein|me|in|par|pe)?\s*)?([\w\u0300-\u036F\u0900-\u097F .'-]{1,40}?)\s*ko\s+(?:search|dhundo|dhoondo|kholo|open)\b",
    re.IGNORECASE,
)
_WA_COMPOSITE_MSG_RE = re.compile(
    r"(?:likho|likh|write|type)\s+(?:ki|that)?\s*(.+?)\s*(?:,|\baur\b)?\s*(?:aur\s+)?(?:bhej\s?do|bhejo|send\s?kar\s?do|send\s?karo|send)\b",
    re.IGNORECASE | re.DOTALL,
)
# Contact-first and par-first natural orders:
#   "Panoti ko WhatsApp par message bhejo"
#   "WhatsApp par Priya ko hi bhej do"
#   "WhatsApp par Amit ko likhkar send kar do"
_WA_CONTACT_FIRST_SEND_RE = re.compile(
    r"^\s*(?:whatsapp\s*(?:mein|me|in|par|pe)?\s*)?([\w\u0300-\u036F\u0900-\u097F .'-]{1,40}?)\s*ko\s+(?:(?:(?:whatsapp|wa)\b)\s*(?:par|pe|mein|me)?\s*)?(?:(.+?)\s*?)?(?:message\s+(?:send\s?kar\s?do|send\s?karo|bhejo)|(?:bhej\s?do|bhejo|bhejna|send\s?kar\s?do|send\s?karo|send))\b(?:\s*(?:ki|:)\s*(.+?))?(?:\s+(?:whatsapp|wa)\s*(?:par|pe|mein|me)?)?[.!]?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_WA_PAR_FIRST_SEND_RE = re.compile(
    r"^\s*whatsapp\s*(?:mein|me|in|par|pe)\s+([\w\u0300-\u036F\u0900-\u097F .'-]{1,40}?)\s*ko\s+(?:hi\s+)?(?:(.+?)\s*?)?(?:message\s+send\s?kar\s?do|message\s+send\s?karo|message\s+bhejo|likhkar\s+|likh\s+kar\s+|likho\s+|write\s+)?(?:bhej\s?do|bhejo|bhejna|send\s?kar\s?do|send\s?karo|send)\b(?:\s*(?:ki|:)\s*(.+?))?[.!]?\s*$",
    re.IGNORECASE | re.DOTALL,
)
# Par-first draft: "WhatsApp par Amit ko likho: Kal milte hain" (no send verb —
# draft-only semantics preserved: typed, never sent).
_WA_PAR_DRAFT_RE = re.compile(
    r"^\s*whatsapp\s*(?:mein|me|in|par|pe)\s+([\w\u0300-\u036F\u0900-\u097F .'-]{1,40}?)\s*ko\s+(?:likho|likh|write|type|draft|compose)\s*[:\-]?\s*(.+?)\s*[.!]?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_WA_MENU_RE = re.compile(r"\b3\s*dot|three\s*dot|menu\b", re.IGNORECASE)
# Words that occupy the message slot without being message content ("Sohrab ko ye bhej do",
# "Amit ko likhkar send kar do", "Priya ko hi bhej do" — the Hinglish emphatic particle).
# They must trigger a clarification, never a literal send of the placeholder word.
_WA_PLACEHOLDER_MSG = {"ye", "yeh", "this", "that", "it", "likhkar", "likh ke", "likhke", "message", "msg"}
# "hi"/"hello" are real greeting bodies, not placeholders — a user who says
# "Sohrab ko Hi send karo" means exactly "Hi". Only contentless words above
# trigger a clarify-ask.


_WA_SEARCH_ONLY_RE = re.compile(
    r"^\s*(?:whatsapp\s*(?:par|pe|mein|me|in)?\s*)?(?:search|find|dhundo|khojo)\s+(?:for\s+)?"
    r"([\w .&'()-]{2,48}?)\s*(?:\s+in\s+whatsapp|\s+on\s+whatsapp|\s+whatsapp\s+par|\s+whatsapp\s+pe)?\s*[.!]?\s*$",
    re.IGNORECASE,
)
_WA_SEARCH_SEND_RE = re.compile(
    r"^\s*(?:whatsapp\s*(?:par|pe|mein|me|in)?\s*)?(?:search|find|dhundo|khojo)\s+(?:for\s+)?"
    r"([\w .&'()-]{2,48}?)\s*(?:\s+in\s+whatsapp|\s+on\s+whatsapp|\s+whatsapp\s+par|\s+whatsapp\s+pe)?\s*"
    r"(?:and|aur|then|phir|)\s*(?:send|tell|message|likho|likhkar|bhejo|bhej)\s+(?:to\s+(?:them|him|her|it)\s*)?"
    r"[:\-]?\s*(.+?)\s*[.!]?\s*$",
    re.IGNORECASE,
)


_WA_SEARCH_HINGLISH_RE = re.compile(
    r"^\s*whatsapp\s*(?:par|pe|mein|me|in)?\s+([\w .&'()-]{2,48}?)\s+search\s+"
    r"(?:karo|kar|kro|kijiye|karein)\s*(?:(?:aur|and|phir|then)\s+(.+?)\s*)?[.!]?\s*$",
    re.IGNORECASE,
)

_WA_SAVE_HINGLISH_RE = re.compile(
    r"^\s*(?:whatsapp\s*(?:par|pe|mein|me|in)?\s+)?"
    r"(?:number\s+)?([+\d][\d\s\-()]{5,18}\d)\s*(?:ko|to)?\s+"
    r"([\w\u0300-\u036F\u0900-\u097F .'\-]{1,60}?)\s*(?:ke\s+naam\s+se|naam\s+se|se|as|name\s+se)\s+"
    r"(?:whatsapp\s*(?:par|pe|mein|me|in)?\s*)?(?:save|add)\s*(?:karo|kar\s*do|kro|kijiye|karein|karna\s*hai|kar)?\s*[.!]?\s*$",
    re.IGNORECASE,
)

_WA_SAVE_EN_RE = re.compile(
    r"^\s*(?:save|add)\s+(?:whatsapp\s+)?(?:contact\s+|number\s+)?"
    r"([+\d][\d\s\-()]{5,18}\d)\s+(?:as|named|with\s+name)\s+"
    r"([\w\u0300-\u036F\u0900-\u097F .'\-]{1,60}?)\s*"
    r"(?:(?:in|on)\s+whatsapp\s*)?[.!]?\s*$",
    re.IGNORECASE,
)


def _wa_save_contact_intent(text: str) -> Intent | None:
    """Match single-step WhatsApp contact save requests (Hindi/Hinglish/English)."""
    if not _WA_MENTION.search(text):
        return None
    if re.search(r"\b(?:aur|and|phir|then)\b.*\b(?:send|bhejo|bhej|likho|message|msg)\b", text, re.IGNORECASE):
        return None
    for pat in (_WA_SAVE_HINGLISH_RE, _WA_SAVE_EN_RE):
        m = pat.match(text)
        if m:
            num = re.sub(r"\s+", " ", m.group(1)).strip()
            name = re.sub(r"\s+", " ", m.group(2)).strip(" ,.")
            digits = re.sub(r"\D", "", num)
            if 6 <= len(digits) <= 15 and name:
                return Intent(
                    "pc_whatsapp_save_contact",
                    {"number": num, "name": name},
                    f"save WhatsApp contact {name} ({num})",
                )
    return None


def _wa_search_intent(text: str) -> Intent | None:
    """'Search Physics Wallah in WhatsApp' -> search-only; '... and send hello' -> send."""
    if re.search(r"\b(?:without\s+sending|do\s+not\s+send|don't\s+send|bina\s+bheje|mat\s+bhejo|mat\s+bhejna)\b", text, re.IGNORECASE):
        m_srch = re.search(r"\bsearch\s+(?:whatsapp\s+(?:for|par|mein)\s+)?([\w .'-]{2,48}?)(?:\s+(?:and|without|if|,)|$)", text, re.IGNORECASE)
        if m_srch:
            q = re.sub(r"^(?:whatsapp\s+(?:for|par|mein)\s+)", "", m_srch.group(1), flags=re.IGNORECASE).strip(" ,.")
            if q:
                return Intent("pc_whatsapp_search", {"query": q}, f"search {q} in whatsapp")
        return None
    m = _WA_SEARCH_SEND_RE.match(text)
    if m and m.group(1).strip():
        message = m.group(2).strip(" ,.")
        if message:
            return Intent("pc_whatsapp_send", {"contact": m.group(1).strip(), "message": message}, f"search {m.group(1).strip()} and send")
    m = _WA_SEARCH_HINGLISH_RE.match(text)
    if m and m.group(1).strip():
        rest = (m.group(2) or "").strip()
        message = ""
        send_verb = re.search(r"\b(bhejo|bhej|bhejna|send|likho|likh|message)\b\s*[:\-]?\s*(.*)$", rest, re.IGNORECASE)
        if send_verb:
            message = send_verb.group(2).strip(" ,.") or send_verb.string[: send_verb.start()].strip(" ,. ,")
        if message:
            return Intent("pc_whatsapp_send", {"contact": m.group(1).strip(), "message": message}, f"search {m.group(1).strip()} and send")
        if rest:
            return None
        return Intent("pc_whatsapp_search", {"query": m.group(1).strip()}, f"search {m.group(1).strip()} in whatsapp")
    m = _WA_SEARCH_ONLY_RE.match(text)
    if m and m.group(1).strip():
        return Intent("pc_whatsapp_search", {"query": m.group(1).strip()}, f"search {m.group(1).strip()} in whatsapp")
    return None


def _whatsapp_intent(text: str) -> Intent | None:
    """Draft and send are distinct: draft never sends, send needs approval."""
    if not _WA_MENTION.search(text) and re.search(
        r"\b(?:notepad|word|excel|chrome|edge|browser|calculator|editor|terminal|powershell|cmd)\b",
        text,
        re.IGNORECASE,
    ):
        return None
    if re.search(r"\b(?:without\s+sending|do\s+not\s+send|don't\s+send|bina\s+bheje|mat\s+bhejo|mat\s+bhejna)\b", text, re.IGNORECASE):
        m_srch = re.search(r"\bsearch\s+(?:whatsapp\s+(?:for|par|mein)\s+)?([\w .'-]{2,48}?)(?:\s+(?:and|without|if|,)|$)", text, re.IGNORECASE)
        if m_srch:
            q = re.sub(r"^(?:whatsapp\s+(?:for|par|mein)\s+)", "", m_srch.group(1), flags=re.IGNORECASE).strip(" ,.")
            if q:
                return Intent("pc_whatsapp_search", {"query": q}, f"search {q} in whatsapp")
        return None
    save_intent = _wa_save_contact_intent(text)
    if save_intent is not None:
        return save_intent
    composite_msg = _WA_COMPOSITE_MSG_RE.search(text)
    composite_contact = _WA_COMPOSITE_CONTACT_RE.search(text)
    if composite_msg is not None and composite_contact is not None:
        message = composite_msg.group(1).strip(" ,.")
        contact = composite_contact.group(1).strip(" ,.")
        if message and contact:
            args: dict[str, Any] = {"contact": contact, "message": message}
            if _WA_MENU_RE.search(text):
                args["menu_first"] = True
            return Intent(
                "pc_whatsapp_send",
                args,
                f"send to {contact}",
            )
    # Natural send orders without "likho ...": "Panoti ko WhatsApp par message bhejo",
    # "WhatsApp par Priya ko hi bhej do", "WhatsApp par Amit ko likhkar send kar do".
    # A missing message ("Sohrab ko ye bhej do") must ask, never invent content.
    cf = _WA_CONTACT_FIRST_SEND_RE.search(text) or _WA_PAR_FIRST_SEND_RE.search(text)
    if cf is not None:
        contact = (cf.group(1) or "").strip(" ,.")
        message = (cf.group(2) or "").strip(" ,. '") if cf.lastindex >= 2 else ""
        if message and not " " in message and message.lower() in ("ssage", "essage", "message"):
            message = ""  # verb-fragment leak: the real content, if any, is in group(3)
        if cf.lastindex >= 3 and cf.group(3):
            # group(2) can hold a verb-phrase fragment ("message bhejo") OR an
            # article ("ek message bhejo ki …"); an explicit "ki/:" group is the
            # user's real content and ALWAYS wins over a fragment before the verb.
            g3 = cf.group(3).strip(" ,. '")
            if g3 and (not message or message.lower() in _WA_PLACEHOLDER_MSG or len(message.split()) <= 2):
                message = g3
            elif g3:
                pass  # keep group(2): it is real content before the verb
        if contact and message and message.lower() not in _WA_PLACEHOLDER_MSG:
            args = {"contact": contact, "message": message}
            if _WA_MENU_RE.search(text):
                args["menu_first"] = True
            return Intent("pc_whatsapp_send", args, f"send to {contact}")
        # contact without message text ("Sohrab ko ye bhej do"): fall through to the
        # model loop, which asks what to send — never invent message content.
    par_draft = _WA_PAR_DRAFT_RE.search(text)
    if par_draft is not None and composite_msg is None:
        contact = (par_draft.group(1) or "").strip(" ,.")
        message = (par_draft.group(2) or "").strip(" ,. '")
        if message.lower().startswith("ki "):
            message = message[3:].strip(" ,. '")
        if contact and message and message.lower() not in _WA_PLACEHOLDER_MSG:
            return Intent(
                "pc_whatsapp_compose",
                {"contact": contact, "message": message},
                f"draft to {contact}",
            )
    if _WA_MENTION.search(text) and _WA_MENU_RE.search(text) and composite_msg is None:
        contact = composite_contact.group(1).strip(" ,.") if composite_contact else ""
        return Intent("pc_whatsapp_menu", {"contact": contact}, "open the three-dot menu")
    draft = _WA_DRAFT_RE.search(text)
    if draft is not None:
        message = draft.group(1).strip(" ,.")
        contact = draft.group(2).strip(" ,.")
        if message.lower().startswith("ki "):
            message = message[3:].strip(" ,.")
        if message and contact:
            return Intent(
                "pc_whatsapp_compose",
                {"contact": contact, "message": message},
                f"draft to {contact}",
            )
    en_send = _WA_EN_SEND_RE.search(text)
    if en_send is not None:
        message = en_send.group(2).strip(" ,.")
        contact = en_send.group(1).strip(" ,.")
        if message and contact:
            return Intent(
                "pc_whatsapp_send",
                {"contact": contact, "message": message},
                f"send to {contact}",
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
    pending_pick = _pending_contact_pick(text)
    if pending_pick is not None:
        return pending_pick
    if _WA_MENTION.search(text) or _WA_DRAFT_RE.search(text) or _WA_SEND_RE.search(text):
        wa_search = _wa_search_intent(text)
        if wa_search is not None:
            return wa_search
        whatsapp = _whatsapp_intent(text)
        if whatsapp is not None:
            return whatsapp
    settings = _settings_intent(text, ctx)
    if settings is not None:
        return settings
    scroll = _scroll_intent(text, ctx)
    if scroll is not None:
        return scroll
    followup = _followup_intent(text, ctx)
    if followup is not None:
        return followup
    prefixed = _browser_prefix_intent(text)
    if prefixed is not None:
        return prefixed
    browser_intent = _browser_intent(text, ctx)
    if browser_intent is not None:
        return browser_intent
    match = _SET_VOLUME_RE.match(text)
    if match:
        level = max(0, min(100, int(match.group(1))))
        return Intent("pc_volume", {"args": ["set", str(level)]}, f"set volume {level}")
    match = _OPEN_RE.match(text)
    if match:
        return _open_intent(match.group(1))
    match = _OPEN_HINGLISH_RE.match(text)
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


_LEARN_LIST = (
    "rules dikhao",
    "show my rules",
    "saved rules",
    "learned rules",
    "meri rules",
    "rules batao",
    "list rules",
)
_LEARN_DELETE = (
    "bhool jao",
    "bhool ja",
    "forget this",
    "forget the rule",
    "delete the rule",
    "rule delete",
)
_LEARN_DISABLE = ("disable karo", "disable this rule", "band karo rule", "rule disable")
_LEARN_ENABLE = ("enable karo", "dobara enable", "enable this rule", "rule enable", "phir se chalu")
_LEARN_UPDATE = (
    "update karo",
    "update this rule",
    "badal do",
    "change the rule",
    "rule update",
    "ab edge use karna",
    "ab chrome use karna",
    "ab brave use karna",
)
_LEARN_REMEMBER = (
    "yaad rakhna",
    "yaad rakho",
    "remember this",
    "next time",
    "agle baar",
    "aage se",
    "always use",
    "hamesha",
    "dobara mat",
    "dubara mat",
    "never again",
    "keep in mind",
    "note kar lo",
    "note karle",
)
_LEARN_TRIGGERS = (
    "chrome",
    "edge",
    "brave",
    "youtube",
    "whatsapp",
    "notepad",
    "calculator",
    "explorer",
    "gmail",
    "telegram",
    "spotify",
)


_LEARN_ENABLE = ("enable karo", "enable this rule", "chalu karo rule", "rule enable", "dobara enable")
_LEARN_ACTIVE = ("active rules", "rules active", "kaunse rules active", "active hain")
_LEARN_UPDATE = ("update karo", "update this rule", "badal do", "change the rule", "rule update")


def _learn_intent(text: str) -> Intent | None:
    import learning

    low = text.lower()
    if any(m in low for m in _LEARN_LIST):
        return Intent("pc_learn", {"action": "list"}, "list learned rules")
    if any(m in low for m in _LEARN_ENABLE):
        return Intent("pc_learn", {"action": "enable", "rule_id": text}, "enable a learned rule")
    if any(m in low for m in _LEARN_DISABLE):
        return Intent("pc_learn", {"action": "disable", "rule_id": text}, "disable a learned rule")
    if any(m in low for m in _LEARN_DELETE):
        return Intent("pc_learn", {"action": "delete", "rule_id": text}, "forget a learned rule")
    if any(m in low for m in _LEARN_UPDATE):
        browser = next((b for b in _BROWSER_NAMES if b in low), "")
        return Intent(
            "pc_learn",
            {
                "action": "update",
                "rule_id": text,
                "correct": browser or text,
                "trigger": "browser" if browser else "",
            },
            "update a learned rule",
        )
    if not any(m in low for m in _LEARN_REMEMBER):
        return None
    parsed = learning.extract_correction(text)
    return Intent(
        "pc_learn",
        {
            "action": "add",
            "mistake": parsed["mistake"],
            "correct": parsed["correct"],
            "trigger": parsed["trigger"],
            "rule_action": parsed["action"],
        },
        "remember a correction",
    )


_BROWSER_GENERIC = ("browser", "web browser", "internet browser", "brauzer")
_BROWSER_NAMES = ("chrome", "edge", "brave")


def _rule_browser(rule: dict[str, Any]) -> str:
    """Extract the browser a saved rule asks for, or an empty string."""
    for key in ("correct", "trigger", "mistake"):
        blob = str(rule.get(key) or "").lower()
        for name in _BROWSER_NAMES:
            if name in blob:
                return name
    return ""


def _apply_rules(
    intents: list[Intent], text: str
) -> tuple[list[Intent], list[dict[str, Any]], Intent | None]:
    """Apply saved correction rules to browser-opening intents.

    Returns the rewritten intents, the rules that were applied, and a
    clarification intent when two saved browser rules disagree.
    """
    if not any(i.tool == "pc_open_url" for i in intents):
        return intents, [], None

    import learning

    outcome = learning.store.match_sync(text, action="pc_open_url")
    if outcome.get("conflict"):
        browsers = {
            _rule_browser(c)
            for c in (outcome.get("candidates") or [])
            if _rule_browser(c)
        }
        if len(browsers) == 1:
            wanted = browsers.pop()
            rewritten = [
                Intent(i.tool, {**i.arguments, "browser": wanted}, i.label)
                if i.tool == "pc_open_url" and not i.arguments.get("browser")
                else i
                for i in intents
            ]
            changed = rewritten != intents
            first = (outcome.get("candidates") or [{}])[0]
            return rewritten, ([first] if changed else []), None
        return (
            intents,
            [],
            Intent(
                "__clarify__",
                {"message": str(outcome.get("message") or "saved rules conflict")},
                "clarify conflicting rules",
            ),
        )
    rule = outcome.get("rule")
    if not isinstance(rule, dict):
        return intents, [], None
    wanted = _rule_browser(rule)
    if not wanted:
        return intents, [], None
    rewritten: list[Intent] = []
    applied = False
    for intent in intents:
        if intent.tool == "pc_open_url" and not intent.arguments.get("browser"):
            rewritten.append(
                Intent(
                    intent.tool,
                    {**intent.arguments, "browser": wanted},
                    intent.label,
                )
            )
            applied = True
        else:
            rewritten.append(intent)
    return rewritten, ([rule] if applied else []), None


_RANDOM_PERMISSION_IN_TOOL = ("pc_whatsapp_send",)


def _pending_contact_pick(text: str) -> Intent | None:
    """'anyone randomly send' after an ambiguity question -> send to one of the
    contacts that were just offered, chosen at random. Needs the pending state,
    so it never picks an unrelated contact."""
    if not tools.looks_like_random_permission(text or ""):
        return None
    try:
        pending = tools.pop_pending_contact()
    except Exception:
        return None
    if not pending:
        return None
    contact = random.choice(pending["candidates"])
    return Intent(
        "pc_whatsapp_send",
        {"contact": contact, "message": pending.get("message") or ""},
        f"send the message to {contact}",
    )


def match(message: str, ctx: dict[str, Any] | None = None) -> list[Intent] | None:
    """Return a deterministic plan for obvious commands, else None."""
    raw_message = message
    # Shared semantic pre-pass: canonicalize natural/mixed/imperfect phrasing
    # and resolve references BEFORE any app-specific parser sees the text.
    message, _sem_notes = semantics.normalize(message, ctx)
    # A pronoun that survived resolution ("usko" with no known prior contact)
    # must NOT become a literal contact name: let the model loop ask.
    if semantics.has_unresolved_pronoun(message):
        return None
    save_intent = _wa_save_contact_intent(raw_message.strip())
    if save_intent is not None:
        return [save_intent]
    intents = _match_raw(message, ctx)
    if not intents:
        return intents
    rewritten, applied, clarify = _apply_rules(intents, _clean(message))
    _LAST_RULES.clear()
    if clarify is not None:
        return [clarify]
    if applied:
        _LAST_RULES.extend(applied)
    return rewritten


def _match_raw(message: str, ctx: dict[str, Any] | None = None) -> list[Intent] | None:
    """Return a deterministic plan for obvious commands, else None.

    Only unambiguous, read-only or harmless-open intents qualify. Anything with
    a side effect that needs a target (send, delete, upload) is left to the model
    so approval and clarification still apply.
    """
    text = _clean(message)
    if not text:
        return None
    learn = _learn_intent(text)
    if learn is not None:
        return [learn]
    if len(text) > 120:
        return None
    pending_pick = _pending_contact_pick(text)
    if pending_pick is not None:
        return [pending_pick]
    wa_search = _wa_search_intent(text) if (
        _WA_MENTION.search(text) or _WA_DRAFT_RE.search(text) or _WA_SEND_RE.search(text)
    ) else None
    if wa_search is not None:
        return [wa_search]
    whatsapp = _whatsapp_intent(text)
    if whatsapp is not None:
        return [whatsapp]
    desktop = _desktop_intent(text)
    if desktop is not None:
        return [desktop]
    keys = _keys_intent(text, ctx)
    if keys is not None:
        return [keys]
    typing = _type_intent(text)
    if typing is not None:
        return [typing]
    if re.search(r"\b(?:send|delete|remove|upload|share|post|buy|pay|email|draft|message|bhej|bhejo|likh)\b", text):
        # Anything that asks for a message/send action is never a scroll command
        # ("Bas ek baar hello bhejna tha" contains "bas" = stop-scroll false positive).
        return None
    scroll = _scroll_intent(text, ctx)
    if scroll is not None:
        return [scroll]
    followup = _followup_intent(text, ctx)
    if followup is not None:
        return [followup]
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
    clarify = next((i for i in intents if i.tool == "__clarify__"), None)
    if clarify is not None:
        return {
            "ok": False,
            "results": [
                {
                    "label": clarify.label,
                    "ok": False,
                    "content": json.dumps(
                        {"ok": False, "message": clarify.arguments.get("message", "")}
                    ),
                }
            ],
            "tools": [],
            "rules_applied": [],
        }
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
        payload.append({"label": intent.label, "ok": result.ok, "content": result.content[:200000]})
    return {
        "ok": ok_all,
        "results": payload,
        "tools": [i.tool for i in intents],
        "rules_applied": [
            {"id": r.get("id"), "correct": r.get("correct")} for r in _LAST_RULES
        ],
    }
