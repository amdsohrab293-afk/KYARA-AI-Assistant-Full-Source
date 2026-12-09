from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

from .util import fail, ok, require_windows

CACHE_PATH = Path(__file__).with_name(".web_cache.json")
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
VIDEO_ID = re.compile(r'"videoId":"([A-Za-z0-9_-]{11})"')
URL_PATTERN = re.compile(r"^(https?://|www\.)", re.IGNORECASE)


def _load_cache() -> dict[str, str]:
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return {str(key): str(value) for key, value in data.items()} if isinstance(data, dict) else {}


def _save_cache(cache: dict[str, str]) -> None:
    try:
        CACHE_PATH.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    except OSError:
        return


def _open(url: str) -> None:
    webbrowser.open(url)


SITE_TITLES = {
    "youtube.com": ("youtube",),
    "google.com": ("google",),
    "gmail.com": ("gmail", "inbox"),
    "mail.google.com": ("gmail", "inbox"),
    "chatgpt.com": ("chatgpt",),
    "github.com": ("github",),
}


def _focus_existing(url: str) -> dict[str, Any] | None:
    """Focus an already-open window for this site instead of opening another tab."""
    host = urllib.parse.urlparse(url).netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    hints = SITE_TITLES.get(host)
    if not hints:
        return None
    try:
        import win32gui
    except ImportError:
        return None
    found: list[tuple[int, str]] = []

    def callback(hwnd: int, _extra: Any) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd) or ""
        lowered = title.lower()
        if any(hint in lowered for hint in hints):
            found.append((hwnd, title))
        return True

    try:
        win32gui.EnumWindows(callback, None)
    except Exception:
        return None
    if not found:
        return None
    hwnd, title = found[0]
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    return {"hwnd": hwnd, "title": title}


def web(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    if not args:
        return fail("usage: web NAME_OR_URL")
    target = " ".join(args).strip()
    cache = _load_cache()
    key = target.lower()
    if URL_PATTERN.match(target):
        url = target if target.lower().startswith("http") else f"https://{target}"
        source = "url"
    elif key in cache:
        url = cache[key]
        source = "cache"
    elif " " not in target and "." in target:
        url = f"https://{target}"
        source = "guess"
    else:
        url = "https://www.google.com/search?q=" + urllib.parse.quote_plus(target)
        source = "search"
    if ctx.get("dry_run"):
        return ok(f"dry-run: would open {url}", url=url, source=source, dry_run=True)
    focused = _focus_existing(url)
    if focused:
        return ok(
            f"focused existing {focused['title'][:80]}",
            url=url,
            source=source,
            focused=True,
            window=focused["title"][:120],
        )
    try:
        _open(url)
    except Exception as exc:
        return fail(f"failed to open {url}: {exc}", url=url)
    if source in {"url", "guess"} and " " not in target:
        cache[key] = url
        _save_cache(cache)
    return ok(f"opened {url} ({source})", url=url, source=source)


def _fetch(url: str, timeout: int = 15) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", "replace")


def youtube(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    if not args:
        return fail("usage: youtube play|search QUERY")
    action = args[0].lower()
    query = " ".join(args[1:]).strip()
    if action not in {"play", "search"}:
        return fail(f"unknown youtube action {action!r}")
    if not query:
        return fail(f"usage: youtube {action} QUERY")
    results_url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(query)
    if ctx.get("dry_run"):
        return ok(
            f"dry-run: would resolve {query!r} via {results_url}",
            query=query,
            results_url=results_url,
            dry_run=True,
        )
    video_id = None
    error = None
    try:
        html = _fetch(results_url)
        match = VIDEO_ID.search(html)
        if match:
            video_id = match.group(1)
    except Exception as exc:
        error = str(exc)
    if action == "search":
        url = results_url
        source = "results"
    elif video_id:
        url = f"https://www.youtube.com/watch?v={video_id}"
        source = "watch"
    else:
        url = results_url
        source = "results-fallback"
    try:
        _open(url)
    except Exception as exc:
        return fail(f"failed to open {url}: {exc}", url=url, query=query)
    message = f"opened {url}"
    if source == "results-fallback":
        message = f"could not resolve a video id, opened results page {url}"
        if error:
            message = f"{message} ({error})"
    return ok(message, url=url, query=query, video_id=video_id, source=source)
