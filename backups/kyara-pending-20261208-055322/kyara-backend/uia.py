from __future__ import annotations

import asyncio
import os
from collections import deque

import entity_match

from typing import Any

import re
import subprocess
import time
from pathlib import Path
from typing import Any

DEFAULT_TIMEOUT = 8.0
POLL = 0.25


def _uia() -> Any:
    try:
        import ctypes

        u32 = ctypes.windll.user32
        h_input = u32.OpenInputDesktop(0, False, 0x01FF)
        if h_input:
            u32.SetThreadDesktop(h_input)
    except Exception:
        pass
    import uiautomation as auto

    return auto


def _norm(text: str) -> str:
    return " ".join((text or "").lower().split())


def _result(ok: bool, message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": ok, "message": message, **extra}


def _windows_sync(limit: int = 40) -> list[dict[str, Any]]:
    auto = _uia()
    root = auto.GetRootControl()
    found: list[dict[str, Any]] = []
    for child in root.GetChildren():
        try:
            name = (child.Name or "").strip()
            if not name:
                continue
            found.append(
                {
                    "title": name[:120],
                    "type": child.ControlTypeName,
                    "handle": int(child.NativeWindowHandle or 0),
                    "pid": int(child.ProcessId or 0),
                }
            )
        except Exception:
            continue
        if len(found) >= limit:
            break
    return found


def _find_window_sync(title: str, timeout: float) -> Any:
    if not (title or "").strip():
        return None  # caller reports a clear "no window title given" error
    auto = _uia()
    needle = _norm(title)
    tokens = [t for t in needle.split() if len(t) > 3]
    deadline = time.monotonic() + timeout
    while True:
        root = auto.GetRootControl()
        fallback = None
        for child in root.GetChildren():
            try:
                name = _norm(child.Name or "")
            except Exception:
                continue
            if not name:
                continue
            if needle and needle in name:
                return child
            if fallback is None and tokens and any(t in name for t in tokens):
                fallback = child
        if fallback is not None:
            return fallback
        if time.monotonic() >= deadline:
            return None
        time.sleep(POLL)


def _focus_sync(title: str, timeout: float) -> dict[str, Any]:
    window = _find_window_sync(title, timeout)
    if window is None:
        if not (title or "").strip():
            return _result(
                False,
                "no window title was given for this action; the command did not say which app to use",
                status="no_window_title",
            )
        return _result(False, f"no window matching {title!r} within {timeout}s")
    hwnd = 0
    try:
        hwnd = int(getattr(window, "NativeWindowHandle", 0) or 0)
    except Exception:
        hwnd = 0
    try:
        window.SetActive()
        window.SetTopmost(False)
    except Exception as exc:
        return _result(False, f"focus failed: {type(exc).__name__}: {exc}")
    if hwnd:
        from adapters import browser as browser_adapter

        if not browser_adapter.focus_window(hwnd):
            front = browser_adapter.foreground()
            return _result(
                False,
                f"could not raise {(window.Name or '')[:60]} above "
                f"{(front.get('title') or 'the current window')[:60]}",
                title=(window.Name or "")[:120],
                foreground_title=front.get("title"),
            )
    return _result(True, f"focused {(window.Name or '')[:80]}", title=(window.Name or "")[:120])


def _rect_of(control: Any) -> dict[str, int] | None:
    """Return a validated screen rectangle for a control, or None.

    UIA reports an empty or inverted rectangle for controls that are not laid
    out (collapsed, virtualised or off-screen). Those are rejected rather than
    returned as a plausible-looking box.
    """
    try:
        box = control.BoundingRectangle
        left, top = int(box.left), int(box.top)
        right, bottom = int(box.right), int(box.bottom)
    except Exception:
        return None
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        return None
    if left < -32768 or top < -32768 or right > 32767 or bottom > 32767:
        return None
    return {
        "left": left,
        "top": top,
        "right": right,
        "bottom": bottom,
        "width": width,
        "height": height,
        "center_x": left + width // 2,
        "center_y": top + height // 2,
    }


def _focus_snapshot() -> dict[str, Any]:
    """Observable focus state, used to tell whether a click did anything."""
    auto = _uia()
    try:
        control = auto.GetFocusedControl()
        return {
            "name": (control.Name or "").strip()[:80],
            "type": control.ControlTypeName,
        }
    except Exception:
        return {}


def _walk(control: Any, depth: int, limit: int, out: list[dict[str, Any]]) -> None:
    if depth <= 0 or len(out) >= limit:
        return
    try:
        children = control.GetChildren()
    except Exception:
        return
    for child in children:
        if len(out) >= limit:
            return
        try:
            name = (child.Name or "").strip()
            kind = child.ControlTypeName
        except Exception:
            continue
        if name:
            out.append(
                {
                    "name": name[:80],
                    "type": kind,
                    "depth": depth,
                    "rect": _rect_of(child),
                }
            )
        _walk(child, depth - 1, limit, out)


def _inspect_sync(title: str, depth: int, limit: int, timeout: float) -> dict[str, Any]:
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"no window matching {title!r}")
    out: list[dict[str, Any]] = []
    cap = max(1, min(limit, 200))
    _walk(window, max(1, min(depth, 6)), cap, out)
    # Descend into WebView2/Chromium DocumentControl when present so web-hosted UIs are visible
    try:
        doc = window.DocumentControl(searchDepth=12)
        if doc.Exists(0.5, 0.1) and len(out) < cap:
            _walk(doc, 22, cap, out)
    except Exception:
        pass
    return _result(True, f"{len(out)} controls", controls=out)


def _find_control_sync(window: Any, name: str, kind: str | None, timeout: float) -> Any:
    auto = _uia()
    needle = _norm(name)
    deadline = time.monotonic() + timeout
    while True:
        stack = [window]
        while stack:
            current = stack.pop()
            try:
                children = current.GetChildren()
            except Exception:
                children = []
            for child in children:
                try:
                    label = _norm(child.Name or "")
                    ctype = child.ControlTypeName
                except Exception:
                    continue
                if needle and needle in label and (kind is None or kind.lower() in ctype.lower()):
                    return child
                stack.append(child)
        if time.monotonic() >= deadline:
            return None
        time.sleep(POLL)


def _locate_sync(
    title: str,
    name: str,
    kind: str | None,
    timeout: float,
    limit: int,
    y_min: int | None = None,
    y_max: int | None = None,
) -> dict[str, Any]:
    """Find controls by accessible name and return their geometry.

    Ambiguity is reported, never resolved by picking a match at random.
    ``y_min``/``y_max`` restrict matches to an on-screen vertical band AND let the
    walk stop at the first in-band hit (the WebView2 full-tree scan costs 4-6 s).
    """
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"no window matching {title!r}", status="no_window")
    needle = _norm(name)
    matches: list[dict[str, Any]] = []
    # DFS order means the first subtree usually holds the topmost match; for limit==1
    # callers a full-tree walk is wasted WebView2 time, so stop at the first located hit.
    early = limit == 1
    stack = [window]
    while stack and len(matches) < limit:
        current = stack.pop()
        try:
            children = current.GetChildren()
        except Exception:
            children = []
        for child in children:
            try:
                label = _norm(child.Name or "")
                ctype = child.ControlTypeName
            except Exception:
                continue
            if needle and needle in label and (kind is None or kind.lower() in ctype.lower()):
                rect = _rect_of(child)
                cy = (rect or {}).get("center_y")
                in_band = (y_min is None or (cy is not None and cy >= y_min)) and (
                    y_max is None or (cy is not None and cy <= y_max)
                )
                if y_min is not None or y_max is not None:
                    # Band-restricted: skip out-of-band elements, stop at first in-band hit.
                    if in_band:
                        matches.append(
                            {
                                "name": (child.Name or "").strip()[:80],
                                "type": ctype,
                                "rect": rect,
                                "located": rect is not None,
                            }
                        )
                        if matches and matches[-1]["located"]:
                            return _result(True, f"located {name!r}", matches=matches)
                else:
                    matches.append(
                        {
                            "name": (child.Name or "").strip()[:80],
                            "type": ctype,
                            "rect": rect,
                            "located": rect is not None,
                        }
                    )
                    if early and matches and matches[-1]["located"]:
                        return _result(True, f"located {name!r}", matches=matches)
            stack.append(child)
    if not matches:
        return _result(
            False, f"no control matching {name!r} in {title!r}", status="not_found", matches=[]
        )
    located = [m for m in matches if m["located"]]
    if not located:
        return _result(
            False,
            f"{len(matches)} match(es) for {name!r} but none has a valid rectangle",
            status="no_geometry",
            matches=matches,
        )
    if len(located) > 1:
        return _result(
            False,
            f"{len(located)} matches for {name!r}; refusing to pick one",
            status="ambiguous",
            matches=located,
        )
    return _result(
        True,
        f"located {located[0]['name']!r}",
        status="unique",
        window=title,
        element=located[0],
        matches=located,
    )


def _foreground_win(title: str, timeout: float = 4.0) -> Any:
    """Force a window to the true foreground (UIA SetActive silently fails on WebView2)."""
    window = _find_window_sync(title, timeout)
    if window is None:
        return None
    hwnd = getattr(window, "NativeWindowHandle", 0) or 0
    try:
        import ctypes
        user32 = ctypes.windll.user32
        if hwnd:
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            time.sleep(0.25)
            user32.keybd_event(0x12, 0, 0, 0)      # Alt down: satisfy foreground lock
            user32.SetForegroundWindow(hwnd)
            user32.keybd_event(0x12, 0, 2, 0)      # Alt up
            time.sleep(0.45)
    except Exception:
        pass
    return window


def _real_press(combo: str) -> None:
    """Send a key chord through real SendInput (WebView2 drops UIA-synthesized keys)."""
    import os
    import sys as _sys
    pc_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".opencode", "skills", "pc-control", "scripts")
    if pc_dir not in _sys.path:
        _sys.path.insert(0, pc_dir)
    try:
        from pcwin.input import press as _press
    except Exception as exc:
        raise RuntimeError(f"pcwin.input unavailable: {exc}") from exc
    _press(combo)


def _real_type(text: str) -> None:
    import os
    import sys as _sys
    pc_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".opencode", "skills", "pc-control", "scripts")
    if pc_dir not in _sys.path:
        _sys.path.insert(0, pc_dir)
    from pcwin.input import type_text as _type
    _type(text)


def _set_clipboard(text: str) -> None:
    import win32clipboard as wcb
    last_err: Exception | None = None
    for _ in range(5):
        try:
            wcb.OpenClipboard()
            try:
                wcb.EmptyClipboard()
                wcb.SetClipboardData(wcb.CF_UNICODETEXT, str(text))
                return
            finally:
                wcb.CloseClipboard()
        except Exception as exc:
            last_err = exc
            time.sleep(0.08)
    if last_err is not None:
        raise last_err


def _get_clipboard() -> str | None:
    import win32clipboard as wcb
    for _ in range(5):
        try:
            wcb.OpenClipboard()
            try:
                if wcb.IsClipboardFormatAvailable(wcb.CF_UNICODETEXT):
                    return str(wcb.GetClipboardData(wcb.CF_UNICODETEXT) or "")
                return ""
            finally:
                wcb.CloseClipboard()
        except Exception:
            time.sleep(0.05)
    return None

# ── WhatsApp structural search-result parsing ────────────────────────────────
#
# The WebView2 tree exposes every WhatsApp search hit as a DataItemControl
# whose Name is a COMPOSITE of "<title> <date> <preview>". The preview is
# ordinary message text, so a naive substring match on that composite treats
# any chat that merely MENTIONS the name as a hit — and the search overlay
# lists MESSAGE hits in their own "Messages" section, where the composite
# still starts with the sender's display name.
#
# The reliable, structural signals (verified against the live tree) are:
#   * a content row contains a nested DataItemControl named "<title> <date>"
#     — that inner name carries the title WITHOUT any preview text;
#   * a section header row ("Chats", "Messages", "Groups in common") has NO
#     nested DataItemControl and repeats its own label as plain TextControls;
#   * the chat list lives in a DataGridControl ("Chat list" / "Search results")
#     inside the WebView2 DocumentControl.
#
# Rows are therefore classified into sections, and only rows in a CHAT
# section are ever eligible to match a contact name.

_WA_SECTION_CONTACTS = {"chats", "contacts", "groups", "groups in common", "frequently contacted"}
_WA_SECTION_MESSAGES = {"messages", "status"}
_WA_DATE_RE = re.compile(
    r"(?i)\s*(?:\d{1,2}:\d{2}\s*(?:am|pm)?\b|yesterday\b|today\b|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)day\b|\d{1,2}/\d{1,2}/\d{2,4}\b)"
)
_WA_UNREAD_RE = re.compile(r"(?i)^\s*\d+\s+unread messages?\s+")
_WA_YOU_RE = re.compile(r"(?i)\s*\(you\)\s*$")


def _wa_split_date(text: str) -> tuple[str, str]:
    """Split a WhatsApp row label into (head, date-token).

    ``"Sohrab 29/11/2026 You deleted this message"`` -> ("Sohrab", "29/11/2026").
    The date is the FIRST date-like token; everything after it is preview.
    """
    raw = str(text or "").strip()
    match = _WA_DATE_RE.search(raw)
    if not match:
        return raw, ""
    head = raw[: match.start()].strip()
    date = raw[match.start() : match.end()].strip()
    return head, date


def _wa_clean_title(head: str) -> str:
    """Normalize a raw title head (strip unread badge and the '(You)' marker)."""
    title = _WA_UNREAD_RE.sub("", str(head or "")).strip()
    title = _WA_YOU_RE.sub("", title).strip()
    return title.strip(" \u00b7\u2022,-")


class _WaRow:
    """One parsed WhatsApp search-result row.

    ``title`` is the real chat title (never preview text) and ``section`` says
    whether the row is a CHAT (eligible to match a contact) or a MESSAGE hit
    (never eligible).
    """

    __slots__ = ("title", "date", "preview", "section", "is_chat", "rect", "texts")

    def __init__(
        self,
        title: str,
        date: str,
        preview: str,
        section: str,
        is_chat: bool,
        rect: dict[str, Any],
        texts: list[str],
    ) -> None:
        self.title = title
        self.date = date
        self.preview = preview
        self.section = section
        self.is_chat = is_chat
        self.rect = rect
        self.texts = texts

    @property
    def cx(self) -> int:
        return int(self.rect.get("center_x") or 0)

    @property
    def cy(self) -> int:
        return int(self.rect.get("center_y") or 0)

    def as_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "date": self.date,
            "preview": self.preview[:120],
            "section": self.section,
            "is_chat": self.is_chat,
            "rect": self.rect,
        }


def _wa_is_section_header(name: str, texts: list[str], has_inner_row: bool) -> bool:
    """A section header repeats its own label as plain text and has no inner row."""
    if has_inner_row:
        return False
    label = _norm(name)
    if not label:
        return False
    if label in _WA_SECTION_CONTACTS or label in _WA_SECTION_MESSAGES:
        return True
    # "Groups in common" and similar composite labels: every text child is the
    # same label, which is how a header renders.
    kids = {_norm(t) for t in texts if t}
    return bool(kids) and kids == {label}


def _wa_row_from_control(control: Any) -> tuple[_WaRow | None, bool]:
    """Parse one DataItemControl into a row (or None) plus a header flag.

    Returns ``(row, is_header)``.
    """
    try:
        outer = (control.Name or "").strip()
    except Exception:
        return None, False
    if not outer:
        return None, False

    # Collect the subtree: named TextControls plus any nested DataItemControl.
    texts: list[str] = []
    inner_rows: list[str] = []
    stack: list[Any] = []
    try:
        stack.extend(list(control.GetChildren()))
    except Exception:
        stack = []
    while stack:
        child = stack.pop(0)
        try:
            ctype = str(child.ControlTypeName or "")
            cname = (child.Name or "").strip()
        except Exception:
            continue
        if ctype == "TextControl" and cname:
            texts.append(cname)
        elif ctype == "DataItemControl" and cname and cname != outer:
            inner_rows.append(cname)
        try:
            stack.extend(list(child.GetChildren()))
        except Exception:
            continue

    rect = _rect_of(control) or {}
    if _wa_is_section_header(outer, texts, bool(inner_rows)):
        return None, True

    # The inner row ("<title> <date>") is the authoritative title source: it
    # carries no preview text. Fall back to the outer name when absent.
    source = inner_rows[0] if inner_rows else outer
    head, date = _wa_split_date(source)
    title = _wa_clean_title(head)
    if not title:
        return None, False

    preview = ""
    if source and outer.startswith(source):
        preview = outer[len(source) :].strip()
    if not preview:
        preview = " ".join(t for t in texts if t not in {title, date}).strip()

    return (
        _WaRow(
            title=title,
            date=date,
            preview=preview,
            section="",
            is_chat=False,
            rect=rect,
            texts=texts,
        ),
        False,
    )


def _wa_collect_rows_sync(title: str, timeout: float = 4.0) -> list[_WaRow]:
    """Collect the visible WhatsApp result rows, classified by section.

    Reads the WebView2 DocumentControl directly (much cheaper than a full
    window tree walk) and returns rows in visual order with their section
    already assigned. ``Chats``-section rows are chat candidates; rows under
    ``Messages`` are message-content hits and are marked ``is_chat=False``.
    """
    window = _find_window_sync(title, timeout)
    if window is None:
        return []
    try:
        doc = window.DocumentControl(searchDepth=12)
        if not doc.Exists(0.5, 0.1):
            return []
    except Exception:
        return []

    # Collect every DataItemControl in the document, but keep only the ones that
    # live inside the chat-list grid: the conversation pane also renders rows
    # (message bubbles) and those must never be treated as search hits.
    all_rows: list[Any] = []
    grids: list[Any] = []
    queue: deque = deque([(doc, 0)])
    while queue:
        node, depth = queue.popleft()
        if depth > 16:
            continue
        try:
            children = list(node.GetChildren())
        except Exception:
            continue
        for child in children:
            try:
                ctype = str(child.ControlTypeName or "")
            except Exception:
                continue
            if ctype == "DataGridControl":
                grids.append(child)
            elif ctype == "DataItemControl":
                all_rows.append(child)
            else:
                queue.append((child, depth + 1))

    grid_rows: set[int] = set()
    for grid in grids:
        stack: deque = deque([(grid, 0)])
        while stack:
            node, depth = stack.popleft()
            if depth > 14:
                continue
            try:
                children = list(node.GetChildren())
            except Exception:
                continue
            for child in children:
                try:
                    ctype = str(child.ControlTypeName or "")
                except Exception:
                    continue
                if ctype == "DataItemControl":
                    grid_rows.add(id(child))
                else:
                    stack.append((child, depth + 1))
    if grid_rows:
        all_rows = [r for r in all_rows if id(r) in grid_rows]

    # Assign sections by walking the rows in visual order: a section header
    # ("Chats", "Messages", ...) owns every row that follows it.
    parsed: list[tuple[int, int, _WaRow | None, bool, str]] = []
    for ctrl in all_rows:
        try:
            name = (ctrl.Name or "").strip()
        except Exception:
            continue
        if not name:
            continue
        row, is_header = _wa_row_from_control(ctrl)
        rect = _rect_of(ctrl) or {}
        parsed.append((int(rect.get("top") or 0), int(rect.get("left") or 0), row, is_header, name))
    parsed.sort(key=lambda item: (item[0], item[1]))

    out: list[_WaRow] = []
    section = ""
    for _top, _left, row, is_header, name in parsed:
        if is_header:
            section = _norm(name)
            continue
        if row is None:
            continue
        row.section = section
        # A row under a MESSAGE section is a message-content hit, never proof
        # that a chat with that name exists. Rows before any header (no section
        # label found) are treated as chats, since that is the WhatsApp default.
        row.is_chat = section not in _WA_SECTION_MESSAGES
        out.append(row)
    return out


_ROW_SPLIT_RE = re.compile(
    r"(?i)\s*(?:\d{1,2}:\d{2}\s*(?:am|pm)?\b|yesterday\b|today\b|(?:mon|tues|wednes|thurs|fri|satur|sun)day\b|\d{1,2}/\d{1,2}/\d{2,4}\b)"
)
_ROW_BADGE_RE = re.compile(r"(?i)^\s*\d+\s+unread messages?\s+")
_SECTION_HEADERS = {"chats", "contacts", "messages", "groups", "status", "frequently contacted"}


def _row_contact(name: str) -> str:
    """Display contact name from a search-result row name (drops preview text)."""
    base = str(name).split("\n", 1)[0]
    base = _ROW_SPLIT_RE.split(base, 1)[0]
    base = _ROW_BADGE_RE.sub("", base).strip(" \u00b7\u2022,-")
    if base.lower() in _SECTION_HEADERS:
        return ""
    return base


def _wa_search_common(title: str, person: str, timeout: float) -> tuple[dict, list, dict | None]:
    """Shared real-input search for WhatsApp: Esc,Esc (leaves any open conversation,
    so the active chat is never a target) -> Ctrl+F -> paste the query (replaces any
    previous one) -> poll visible on-screen result rows. Full display names often
    find nothing while the leading tokens hit, so a second poll with the leading
    tokens runs when needed — broadening the SEARCH never broadens the TARGET.
    Returns (window_rect, rows, error_result)."""
    window = _foreground_win(title, timeout)
    if window is None:
        return {}, [], _result(False, f"no window matching {title!r}")
    try:
        _real_press("esc")
    except Exception as exc:
        return {}, [], _result(False, f"real-input module unavailable: {exc}")
    try:
        _real_press("esc")
        time.sleep(0.5)
        _real_press("esc")
        time.sleep(0.4)
        _real_press("ctrl+f")
        time.sleep(0.9)
        _set_clipboard(person)
        _real_press("ctrl+v")
        time.sleep(0.6)
    except Exception as exc:
        return {}, [], _result(False, f"search input failed: {type(exc).__name__}: {exc}", step="search_type")
    try:
        wr = _window_rect_sync(title, 3.0) or {}

        def _poll(term: str) -> list[tuple[int, int, str]]:
            collected: list[tuple[int, int, str]] = []
            deadline = time.monotonic() + 4.5
            first_seen: float | None = None
            while time.monotonic() < deadline:
                loc = _locate_sync(title, term, None, 2.0, 30)
                for m in loc.get("matches") or []:
                    if not m.get("located") or "dataitem" not in str(m.get("type", "")).lower():
                        continue
                    r = m.get("rect") or {}
                    cy, cx = r.get("center_y"), r.get("center_x")
                    if cy is None or cx is None or not wr:
                        continue
                    if not (wr.get("top", -10**9) <= cy <= wr.get("bottom", 10**9)):
                        continue
                    entry = (int(cx), int(cy), str(m.get("name", ""))[:60])
                    if entry not in collected:
                        collected.append(entry)
                if collected and first_seen is None:
                    first_seen = time.monotonic()
                if collected and first_seen and time.monotonic() - first_seen > 1.2:
                    break
                if not collected:
                    time.sleep(0.3)
            return collected

        rows = _poll(person)
        tokens = person.split()
        if len(tokens) > 1 and not rows:
            rows = _poll(" ".join(tokens[:2]))
        if not rows:
            # A previous search can leave text in the overlay (Esc only clears the
            # box, then closes it) so this Ctrl+F landed nowhere. Full reset:
            # clear/close/leave-chat, reopen the search box fresh and retry once.
            try:
                _real_press("esc")
                time.sleep(0.4)
                _real_press("esc")
                time.sleep(0.4)
                _real_press("esc")
                time.sleep(0.4)
                _real_press("ctrl+f")
                time.sleep(0.9)
                _set_clipboard(person)
                _real_press("ctrl+v")
                time.sleep(0.6)
            except Exception:
                pass
            rows = _poll(person)
            if not rows and len(tokens) > 1:
                rows = _poll(" ".join(tokens[:2]))
    except Exception as exc:
        return {}, [], _result(False, f"result lookup failed: {type(exc).__name__}: {exc}", step="search_read")
    return wr, rows, None


def _wa_filter_rows(rows: list[tuple[int, int, str]], person: str) -> dict[str, str]:
    """Distinct contact names from result rows, keeping only chats whose CONTACT
    NAME relates to the query. WhatsApp's search also lists chats whose message
    previews match ("physics wallah" can surface the active chat that merely
    discusses it); picking one of those would message the wrong conversation."""
    distinct: dict[str, str] = {}
    for entry in rows:
        display = _row_contact(entry[2])
        if display:
            distinct.setdefault(display.lower(), display)
    q_tokens = set(re.findall(r"[a-z0-9]+", person.lower()))

    def _name_relevant(name: str) -> bool:
        n = name.lower()
        return person.lower() in n or all(tok in n for tok in q_tokens)

    return {k: v for k, v in distinct.items() if _name_relevant(v)}


def _composer_value_sync(title: str, timeout: float) -> dict[str, Any]:
    """Read the message composer's current text via UIA ValuePattern.

    The composer still holds the typed message until Enter actually sends it, so
    its value — not window-wide text — is the honest signal for both "the paste
    landed" and "the send went out" (empty again). value=None means unreadable.
    """
    window = _find_window_sync(title, timeout)
    if window is None:
        return {"ok": False, "value": None}
    hit = None
    deadline = time.monotonic() + max(1.5, timeout)
    while time.monotonic() < deadline and hit is None:
        stack = [window]
        while stack and hit is None:
            try:
                children = stack.pop().GetChildren()
            except Exception:
                continue
            for child in children:
                try:
                    if "edit" in str(child.ControlTypeName or "").lower() and (
                        "type a message" in _norm(child.Name or "")
                    ):
                        hit = child
                        break
                except Exception:
                    continue
                stack.append(child)
        if hit is None:
            time.sleep(0.3)
    if hit is None:
        return {"ok": False, "value": None}
    try:
        return {"ok": True, "value": str(hit.GetValuePattern().Value or "")}
    except Exception:
        return {"ok": False, "value": None}


def _search_read_sync(title: str, person: str, timeout: float) -> dict[str, Any]:
    """Search WhatsApp and READ the visible matching chats — nothing is clicked."""
    person = (person or "").strip()
    _, rows, err = _wa_search_common(title, person, timeout)
    if err is not None:
        return err
    distinct = _wa_filter_rows(rows, person)
    candidates = sorted(distinct.values())
    # Esc restores the chat list: the search overlay must not stay open under the
    # user's fingers after a read-only query.
    try:
        _real_press("esc")
        time.sleep(0.3)
    except Exception:
        pass
    if not candidates:
        return _result(
            False,
            f"no WhatsApp chat is NAMED {person!r} (only message previews matched, which are never used)",
            status="no_results",
            step="search_read",
            candidates=[],
        )
    return _result(
        True,
        f"{len(candidates)} WhatsApp chat(s) visible for {person!r}: {', '.join(candidates[:6])}",
        status="ambiguous" if len(candidates) > 1 else "found",
        candidates=candidates[:6],
    )


def _search_pick_sync(title: str, person: str, timeout: float) -> dict[str, Any]:
    """Search for a contact and open their chat, all with REAL foreground + input."""
    person = (person or "").strip()
    wr, rows, err = _wa_search_common(title, person, timeout)
    if err is not None:
        return err
    distinct = _wa_filter_rows(rows, person)
    candidates = sorted(distinct.values())
    if not candidates:
        return _result(
            False,
            f"no WhatsApp chat is NAMED {person!r} (only message previews matched, which are never used)",
            status="no_results",
            step="contact_pick",
            candidates=[],
        )
    if len(distinct) > 1 and person.lower() not in distinct:
        return _result(
            False,
            f"multiple contacts matched {person!r}: {', '.join(candidates)}. Please tell me which one to use.",
            status="ambiguous",
            step="contact_pick",
            candidates=candidates,
        )
    key = person.lower() if person.lower() in distinct else next(iter(distinct))
    row = next(entry for entry in rows if _row_contact(entry[2]).lower() == key)
    row_name = _row_contact(row[2])

    try:
        # Target the EXACT resolved row: keyboard selection always opens the first
        # result, which can be a different chat than the one the flow resolved (or
        # the user picked). Use the row's own captured viewport rect and double-click
        # it with real mouse input. Verification below still gates what actually
        # opened, so a stale rect fails safe instead of typing into a wrong chat.
        try:
            from pcwin.input import mouse_click as _mouse_click

            _mouse_click(row[0], row[1], double=True)
        except Exception:
            _real_press("down")
            time.sleep(0.3)
            _real_press("enter")
        # Verify what opened (same anchor as whatsapp_compose): the conversation
        # HEADER in the top strip must name the resolved contact, AND a message
        # composer edit box must be present. The composer's caption is NOT an
        # identity signal — for business chats it reads "Type a message to +91 ..."
        # (a phone number), never the display name. Each UIA probe is a 4-6 s
        # WebView2 tree walk, so the deadline spans several slow iterations.
        deadline = time.monotonic() + 25.0
        opened = False
        header_found = False
        while time.monotonic() < deadline:
            head = _locate_sync(
                title, row_name, None, 1.0, 3, y_min=wr.get("top", 0) - 20, y_max=wr.get("top", 0) + 180
            )
            header_found = any(m.get("located") for m in head.get("matches") or [])
            if header_found:
                comp = _locate_sync(title, "Type a message", "edit", 1.0, 2)
                comp_hits = [m for m in comp.get("matches") or [] if m.get("located")]
                if comp_hits:
                    opened = True
                    break
            time.sleep(0.8)
        return _result(
            True,
            f"opened {row_name!r} chat from search results",
            row=row[2],
            picked="row_double_click",
            composer_verified=opened,
        )
    except Exception as exc:
        return _result(False, f"pick failed: {type(exc).__name__}: {exc}", step="contact_pick")


async def search_pick(title: str, person: str, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_search_pick_sync, title, person, timeout)


async def composer_value(title: str, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_composer_value_sync, title, timeout)


async def search_read(title: str, person: str, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_search_read_sync, title, person, timeout)


def _click_sync(title: str, name: str, kind: str | None, timeout: float) -> dict[str, Any]:
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"no window matching {title!r}")
    control = _find_control_sync(window, name, kind, timeout)
    if control is None:
        return _result(False, f"no control matching {name!r} in {title!r}")
    before = _focus_snapshot()
    try:
        control.Click(simulateMove=False)
    except Exception as exc:
        return _result(False, f"click failed: {type(exc).__name__}: {exc}")
    after = _focus_snapshot()
    changed = before != after
    return _result(
        True,
        f"clicked {name!r}" + (" (state changed)" if changed else " (no observable change)"),
        verified=changed,
        before=before,
        after=after,
    )


def _type_sync(title: str, name: str | None, text: str, timeout: float) -> dict[str, Any]:
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"no window matching {title!r}")
    try:
        window.SetActive()
    except Exception:
        pass
    if name:
        control = _find_control_sync(window, name, None, timeout)
        if control is None:
            return _result(False, f"no control matching {name!r}")
        try:
            control.SetFocus()
            control.SendKeys(text, waitTime=0.01)
            return _result(True, f"typed into {name!r}")
        except Exception as exc:
            return _result(False, f"type failed: {type(exc).__name__}: {exc}")
    try:
        auto = _uia()
        auto.SendKeys(text, waitTime=0.01)
        return _result(True, "typed into focused window")
    except Exception as exc:
        return _result(False, f"type failed: {type(exc).__name__}: {exc}")


def _keys_sync(title: str, keys: str, timeout: float) -> dict[str, Any]:
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"no window matching {title!r}")
    try:
        window.SetActive()
        auto = _uia()
        auto.SendKeys(keys, waitTime=0.02)
        return _result(True, f"sent {keys}")
    except Exception as exc:
        return _result(False, f"keys failed: {type(exc).__name__}: {exc}")


def _read_sync(title: str, limit: int, timeout: float) -> dict[str, Any]:
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"no window matching {title!r}")
    texts: list[str] = []
    stack = [window]
    while stack and len(texts) < limit:
        current = stack.pop()
        try:
            children = current.GetChildren()
        except Exception:
            children = []
        for child in children:
            try:
                name = (child.Name or "").strip()
                kind = child.ControlTypeName
            except Exception:
                continue
            if name and kind in {"TextControl", "EditControl", "DocumentControl", "ListItemControl"}:
                texts.append(name[:200])
            stack.append(child)
    return _result(True, f"{len(texts)} text nodes", text=texts[:limit])


def _wait_sync(title: str, name: str | None, timeout: float) -> dict[str, Any]:
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"window {title!r} did not appear within {timeout}s")
    if not name:
        return _result(True, f"window {title!r} is present")
    control = _find_control_sync(window, name, None, timeout)
    if control is None:
        return _result(False, f"control {name!r} did not appear within {timeout}s")
    return _result(True, f"control {name!r} is present")


def _scroll_sync(
    title: str, direction: str, steps: int, delay: float, timeout: float
) -> dict[str, Any]:
    """Scroll a window in small increments with a pause between each."""
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"no window matching {title!r}")
    code = 0x22 if direction == "down" else 0x21
    try:
        window.SetActive()
        auto = _uia()
        for _ in range(max(1, steps)):
            auto.SendKey(code)
            time.sleep(max(0.0, delay))
        return _result(
            True,
            f"scrolled {direction} {steps} step(s)",
            direction=direction,
            steps=steps,
            delay=delay,
        )
    except Exception as exc:
        return _result(False, f"scroll failed: {type(exc).__name__}: {exc}")


async def _run(fn: Any, *args: Any) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(fn, *args)
    except Exception as exc:
        return _result(False, f"{type(exc).__name__}: {exc}")


async def windows(limit: int = 40) -> dict[str, Any]:
    found = await _run(_windows_sync, limit)
    if isinstance(found, list):
        return _result(True, f"{len(found)} windows", windows=found)
    return found


async def focus(title: str, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_focus_sync, title, timeout)


async def inspect(title: str, depth: int = 3, limit: int = 60, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_inspect_sync, title, depth, limit, timeout)


async def locate(
    title: str,
    name: str,
    kind: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    limit: int = 20,
    y_min: int | None = None,
    y_max: int | None = None,
) -> dict[str, Any]:
    return await _run(_locate_sync, title, name, kind, timeout, limit, y_min, y_max)


def _window_rect_sync(title: str, timeout: float = DEFAULT_TIMEOUT) -> dict[str, int] | None:
    """Screen rectangle of the first top-level window matching ``title``."""
    window = _find_window_sync(title, timeout)
    if window is None:
        return None
    return _rect_of(window)


async def window_rect(title: str, timeout: float = DEFAULT_TIMEOUT):
    return await _run(_window_rect_sync, title, timeout)


async def real_press(title: str, combo: str, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """Run a real SendInput key chord against a force-foregrounded window."""
    def _op() -> dict[str, Any]:
        try:
            _foreground_win(title, timeout)
            _real_press(combo)
            return _result(True, f"sent {combo}")
        except Exception as exc:
            return _result(False, f"{type(exc).__name__}: {exc}")
    return await _run(_op)


async def set_clipboard(text: str) -> dict[str, Any]:
    def _op() -> dict[str, Any]:
        try:
            _set_clipboard(text)
            return _result(True, "clipboard set")
        except Exception as exc:
            return _result(False, f"{type(exc).__name__}: {exc}")
    return await _run(_op)


async def click(title: str, name: str, kind: str | None = None, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_click_sync, title, name, kind, timeout)


async def type_text(title: str, text: str, name: str | None = None, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_type_sync, title, name, text, timeout)


async def keys(title: str, keys: str, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_keys_sync, title, keys, timeout)


async def read(title: str, limit: int = 40, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_read_sync, title, limit, timeout)


async def wait_for(title: str, name: str | None = None, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_wait_sync, title, name, timeout)


async def scroll(
    title: str,
    direction: str = "down",
    steps: int = 3,
    delay: float = 0.6,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    return await _run(_scroll_sync, title, direction, steps, delay, timeout)


def _navigate_sync(title: str, url: str, timeout: float) -> dict[str, Any]:
    """Point an existing window at ``url`` through its address bar."""
    window = _find_window_sync(title, timeout)
    if window is None:
        return _result(False, f"no window matching {title!r}")
    try:
        window.SetActive()
        auto = _uia()
        auto.SendKeys("{Ctrl}l", waitTime=0.05)
        time.sleep(0.25)
        auto.SendKeys(url, waitTime=0.02)
        time.sleep(0.15)
        auto.SendKey(0x0D)
        time.sleep(0.4)
    except Exception as exc:
        return _result(False, f"{type(exc).__name__}: {exc}")
    return _result(True, f"navigated to {url}", url=url)


async def navigate(title: str, url: str, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return await _run(_navigate_sync, title, url, timeout)


KNOWN_FOLDERS = {
    "downloads": "Downloads",
    "documents": "Documents",
    "desktop": "Desktop",
    "pictures": "Pictures",
    "music": "Music",
    "videos": "Videos",
}


def _folder_path(name: str) -> Path | None:
    key = _norm(name)
    if key in KNOWN_FOLDERS:
        candidate = Path.home() / KNOWN_FOLDERS[key]
        if candidate.is_dir():
            return candidate
        onedrive = Path(os.environ.get("OneDrive", "")) / KNOWN_FOLDERS[key]
        if onedrive.is_dir():
            return onedrive
        return None
    candidate = Path(os.path.expandvars(os.path.expanduser(name)))
    return candidate if candidate.is_dir() else None


def _explorer_sync(target: str) -> dict[str, Any]:
    path = _folder_path(target)
    if path is None:
        return _result(False, f"folder not found: {target}")
    try:
        subprocess.Popen(["explorer.exe", str(path)])
    except OSError as exc:
        return _result(False, f"explorer failed: {exc}")
    return _result(True, f"opened {path}", path=str(path))


async def explorer_open(target: str) -> dict[str, Any]:
    return await _run(_explorer_sync, target)


def _windows_version_sync() -> dict[str, Any]:
    import platform

    return _result(
        True,
        f"{platform.system()} {platform.release()} {platform.version()}",
        system=platform.system(),
        release=platform.release(),
        version=platform.version(),
        build=platform.win32_ver()[1] if hasattr(platform, "win32_ver") else "",
        machine=platform.machine(),
    )


async def windows_version() -> dict[str, Any]:
    return await _run(_windows_version_sync)


def _click_ui_sync(
    description: str, action: str, window_title: str, timeout: float
) -> dict[str, Any]:
    """Find a visible element by its accessible name, move the real cursor to
    it and click — never a guessed coordinate."""
    import ctypes

    description = (description or "").strip()
    if not description:
        return _result(False, "describe which button or control to click", status="no_description")
    auto = _uia()
    tokens = [t for t in _norm(description).split() if len(t) > 2]
    if not tokens:
        tokens = [_norm(description)]
    host = _find_window_sync(window_title, timeout) if (window_title or "").strip() else None
    root = host if host is not None else auto.GetForegroundControl()
    if root is None:
        return _result(False, "no window to search; name the app or click somewhere visible", status="no_window")

    matches: list[tuple[int, Any, str]] = []
    scanned = 0

    def _walk(control, depth):
        nonlocal scanned
        if depth > 9 or scanned > 900:
            return
        for child in control.GetChildren():
            scanned += 1
            if scanned > 900:
                return
            try:
                name = _norm(child.Name or "")
            except Exception:
                continue
            if name:
                hit = sum(1 for t in tokens if t in name)
                if hit:
                    matches.append((hit, child, name))
            _walk(child, depth + 1)

    deadline = time.monotonic() + max(1.5, timeout)
    while time.monotonic() < deadline and not matches:
        matches.clear()
        _walk(root, 0)
        if not matches:
            time.sleep(0.5)

    if not matches:
        return _result(
            False,
            f"no element matching {description!r} was found on screen — nothing was clicked",
            status="element_not_found",
        )
    matches.sort(key=lambda m: m[0], reverse=True)
    top = matches[0][0]
    tied = [m for m in matches if m[0] == top]
    distinct = []
    seen: set[str] = set()
    for _, _, name in tied:
        if name not in seen:
            seen.add(name)
            distinct.append(name)
    if len(distinct) > 1:
        return _result(
            False,
            f"multiple controls match {description!r}: {distinct[:5]} — tell me which one",
            status="ambiguous",
            candidates=distinct[:5],
        )
    control = tied[0][1]
    try:
        x, y = control.GetClickablePoint()
    except Exception:
        rect = control.BoundingRectangle
        x, y = (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
    x, y = int(x), int(y)
    u32 = ctypes.windll.user32
    u32.SetCursorPos(x, y)
    time.sleep(0.15)
    actions = {
        "click": (2, 4),
        "left": (2, 4),
        "double": (2 | 4, 2 | 4),  # handled below
        "right": (8, 16),
    }
    if action == "double":
        for _ in range(2):
            u32.mouse_event(2, 0, 0, 0, 0)
            u32.mouse_event(4, 0, 0, 0, 0)
    else:
        down, up = actions.get(action or "click", (2, 4))
        u32.mouse_event(down, 0, 0, 0, 0)
        u32.mouse_event(up, 0, 0, 0, 0)
    time.sleep(0.3)
    cx, cy = ctypes.c_long(0), ctypes.c_long(0)
    u32.GetCursorPos(ctypes.byref(cx), ctypes.byref(cy))
    return _result(
        True,
        f"{action or 'click'}ed {tied[0][2][:60]!r} at ({x}, {y}); cursor is there now",
        element=tied[0][2][:80],
        x=x,
        y=y,
        cursor=(int(cx.value), int(cy.value)),
        action=action or "click",
        scanned=scanned,
    )


async def click_ui(
    description: str, action: str = "click", window_title: str = "", timeout: float = 12.0
) -> dict[str, Any]:
    return await _run(_click_ui_sync, description, action, window_title, timeout)


def _read_edit_value(control: Any, window_title: str = "WhatsApp") -> str | None:
    """Read an EditControl's text via UIA ValuePattern, TextPattern, focused clipboard, or local OCR."""
    if control is not None:
        try:
            vp = control.GetValuePattern()
            if vp is not None:
                val = str(vp.Value or "").strip()
                if val:
                    return val
        except Exception:
            pass
        try:
            tp = control.GetTextPattern()
            if tp is not None and tp.DocumentRange is not None:
                tval = str(tp.DocumentRange.GetText(-1) or "").strip()
                if tval:
                    return tval
        except Exception:
            pass
        # Focused-control clipboard read-back using sentinel so we never read stale/intended text
        rect = _rect_of(control)
        try:
            sentinel = "__KYARA_READBACK_EMPTY__"
            _set_clipboard(sentinel)
            try:
                control.SetFocus()
            except Exception:
                pass
            if rect:
                _click_rect_center(rect)
            _real_press("ctrl+a")
            time.sleep(0.08)
            _real_press("ctrl+c")
            time.sleep(0.15)
            cval = _get_clipboard()
            if cval is not None and cval != sentinel and cval.strip():
                return cval.strip()
        except Exception:
            pass
        if rect:
            try:
                import screen

                snap = screen.understand_local(window_title, depth=4, limit=40, with_ocr=True, timeout=4.0)
                words = [
                    w for w in (snap.get("ocr_words") or [])
                    if isinstance(w.get("rect"), dict)
                    and rect["left"] - 10 <= w["rect"].get("center_x", -1) <= rect["right"] + 10
                    and rect["top"] - 10 <= w["rect"].get("center_y", -1) <= rect["bottom"] + 10
                ]
                words.sort(key=lambda w: w["rect"].get("left", 0))
                joined = " ".join(str(w.get("text") or "") for w in words).strip()
                if joined:
                    return joined
            except Exception:
                pass
    return None


def _click_rect_center(rect: dict[str, int]) -> None:
    import ctypes

    u32 = ctypes.windll.user32
    u32.SetCursorPos(int(rect["center_x"]), int(rect["center_y"]))
    time.sleep(0.1)
    u32.mouse_event(2, 0, 0, 0, 0)
    u32.mouse_event(4, 0, 0, 0, 0)
    time.sleep(0.25)


def _paste_into_control(control: Any, value: str) -> bool:
    if control is None:
        return False
    rect = _rect_of(control)
    try:
        control.SetFocus()
    except Exception:
        pass
    if rect:
        _click_rect_center(rect)
    _real_press("ctrl+a")
    time.sleep(0.06)
    _real_press("backspace")
    time.sleep(0.06)
    try:
        _real_type(value)
    except Exception:
        _set_clipboard(value)
        _real_press("ctrl+v")
    time.sleep(0.2)
    return True


def _find_any_control(window: Any, names: tuple[str, ...], kind: str | None = None, timeout: float = 3.0) -> Any:
    """Single-pass multi-candidate UIA search (much faster than sequential per-name walks)."""
    needles = [_norm(n) for n in names if _norm(n)]
    if not needles:
        return None
    deadline = time.monotonic() + max(0.2, timeout)
    kind_low = kind.lower() if kind else None
    while True:
        stack = [window]
        while stack:
            current = stack.pop()
            try:
                children = current.GetChildren()
            except Exception:
                children = []
            for child in children:
                try:
                    label = _norm(child.Name or "")
                    ctype = child.ControlTypeName
                except Exception:
                    continue
                if kind_low is None or kind_low in ctype.lower():
                    for needle in needles:
                        if needle in label:
                            return child
                stack.append(child)
        if time.monotonic() >= deadline:
            return None
        time.sleep(POLL)


def _locate_ocr_point(window_title: str, phrases: tuple[str, ...]) -> dict[str, int] | None:
    try:
        import screen

        snap = screen.understand_local(window_title, depth=8, limit=120, with_ocr=True, timeout=6.0)
    except Exception:
        return None
    for ctrl in snap.get("controls") or []:
        cname = _norm(ctrl.get("name") or "")
        if any(_norm(p) in cname for p in phrases) and ctrl.get("rect"):
            return ctrl["rect"]
    words = snap.get("ocr_words") or []
    for p in phrases:
        tokens = _norm(p).split()
        if not tokens:
            continue
        for i in range(len(words) - len(tokens) + 1):
            window_tokens = [_norm(words[i + j].get("text") or "") for j in range(len(tokens))]
            if window_tokens == tokens and isinstance(words[i].get("rect"), dict):
                return words[i]["rect"]
    return None


def _whatsapp_save_contact_sync(
    number: str,
    name: str,
    timeout: float = 55.0,
) -> dict[str, Any]:
    """Save a contact in WhatsApp Desktop using UIA + _real_type + mandatory read-back."""
    import task_checkpoint

    clean_name = (name or "").strip()
    digits = task_checkpoint.normalize_phone_digits(number)
    if not clean_name:
        return _result(False, "contact name is required", verified=False)
    if not (6 <= len(digits) <= 15):
        return _result(False, f"invalid phone number ({len(digits)} digits)", verified=False)

    _t_start = time.monotonic()
    timings_ms: dict[str, int] = {}
    window = _foreground_win("WhatsApp", min(timeout, 4.0))
    if window is None:
        try:
            import subprocess as _sub
            _sub.Popen(["cmd", "/c", "start", "", "whatsapp://"], shell=False)
            time.sleep(3.0)
            window = _foreground_win("WhatsApp", 14.0)
            if window is not None:
                time.sleep(2.5)
        except Exception:
            window = None
    timings_ms["focus_ms"] = int((time.monotonic() - _t_start) * 1000)
    if window is None:
        return _result(False, "WhatsApp Desktop window not found", verified=False, timings_ms=timings_ms)

    # Clear any transient overlay & open Add contact / New Chat -> New Contact inside WebView2 DocumentControl
    _real_press("esc")
    time.sleep(0.2)
    _real_press("esc")
    time.sleep(0.2)
    root = window
    try:
        doc = window.DocumentControl(searchDepth=12)
        if doc.Exists(1, 0.2):
            root = doc
    except Exception:
        pass

    add_contact_btn = _find_any_control(root, ("Add contact",), "Button", 1.2)
    if add_contact_btn is not None and _rect_of(add_contact_btn):
        _click_rect_center(_rect_of(add_contact_btn))
    else:
        new_chat_btn = _find_any_control(root, ("New chat", "New Chat"), "Button", 2.0)
        if new_chat_btn is not None and _rect_of(new_chat_btn):
            _click_rect_center(_rect_of(new_chat_btn))
        else:
            _real_press("ctrl+n")
        time.sleep(0.5)

        new_contact_ctrl = _find_any_control(root, ("New contact", "New Contact"), None, 3.0)
        if new_contact_ctrl is not None and _rect_of(new_contact_ctrl):
            _click_rect_center(_rect_of(new_contact_ctrl))
        else:
            ocr_pt = _locate_ocr_point("WhatsApp", ("New contact",))
            if not ocr_pt:
                _real_press("esc")
                return _result(False, "could not locate 'New contact' option in WhatsApp", verified=False)
            _click_rect_center(ocr_pt)
    time.sleep(0.6)

    # 2. Locate First name and Phone number fields
    name_ctrl = _find_any_control(root, ("First name", "Name", "Full name"), "Edit", 3.0)
    phone_ctrl = _find_any_control(root, ("Phone number", "Phone", "Mobile"), "Edit", 3.0)
    if name_ctrl is None or phone_ctrl is None:
        _real_press("esc")
        return _result(
            False,
            "could not locate Name and Phone fields in WhatsApp New Contact form",
            verified=False,
        )

    # 3. Fill & read-back verify (max 2 attempts; never overwrite an already-verified field)
    verified_fields = False
    name_ok = False
    phone_ok = False
    last_read_name: str | None = None
    last_read_phone: str | None = None
    for _attempt in range(2):
        if not name_ok:
            _paste_into_control(name_ctrl, clean_name)
        if not phone_ok:
            _paste_into_control(phone_ctrl, digits)
        time.sleep(0.25)
        if not name_ok:
            last_read_name = _read_edit_value(name_ctrl, "WhatsApp")
            name_ok = bool(last_read_name and last_read_name.strip() == clean_name)
        if not phone_ok:
            last_read_phone = _read_edit_value(phone_ctrl, "WhatsApp")
            phone_ok = bool(last_read_phone and task_checkpoint.phone_digits_match(digits, last_read_phone))
        if name_ok and phone_ok:
            verified_fields = True
            break

    if not verified_fields:
        _real_press("esc")
        time.sleep(0.2)
        _real_press("esc")
        return _result(
            False,
            "aborted before saving: could not reliably verify name and phone fields",
            verified=False,
            read_name=last_read_name,
            read_phone=last_read_phone,
        )

    # 4. Click Save (or detect existing contact if Save is missing/disabled)
    _t_save = time.monotonic()
    save_ctrl = _find_any_control(root, ("Save contact", "Save Contact", "Save"), "Button", 2.5)
    save_enabled = True
    if save_ctrl is not None:
        try:
            save_enabled = bool(getattr(save_ctrl, "IsEnabled", True))
        except Exception:
            save_enabled = True
    if save_ctrl is not None and save_enabled and _rect_of(save_ctrl):
        _click_rect_center(_rect_of(save_ctrl))
    else:
        save_pt = _locate_ocr_point("WhatsApp", ("Save contact", "Save")) if save_ctrl is None else None
        if save_pt:
            _click_rect_center(save_pt)
        else:
            # Inspect form validation messages (e.g. unregistered number) before closing
            validation_msg = ""
            try:
                form_nodes: list[dict[str, Any]] = []
                _walk(root, 18, 120, form_nodes)
                for fn in form_nodes:
                    txt = str(fn.get("name") or "").strip()
                    low_txt = txt.lower()
                    if any(k in low_txt for k in ("phone number isn't on whatsapp", "invite them", "invalid phone", "enter a valid")):
                        validation_msg = txt
                        break
                if not validation_msg:
                    for fn in form_nodes:
                        txt = str(fn.get("name") or "").strip()
                        if "isn't on whatsapp" in txt.lower() or "not on whatsapp" in txt.lower():
                            validation_msg = txt
                            break
            except Exception:
                pass

            # Close form cleanly
            back_btn = _find_any_control(root, ("Back",), "Button", 0.8)
            if back_btn is not None and _rect_of(back_btn):
                _click_rect_center(_rect_of(back_btn))
            else:
                _real_press("esc")
            time.sleep(0.3)

            if validation_msg:
                timings_ms["save_ms"] = int((time.monotonic() - _t_save) * 1000)
                return _result(
                    False,
                    f"WhatsApp cannot save {number.strip()}: {validation_msg}",
                    verified=False,
                    reason="not_on_whatsapp",
                    validation_message=validation_msg,
                    timings_ms=timings_ms,
                )

            # Search WhatsApp by exact phone digits to see if already saved
            _, num_rows, num_err = _wa_search_common("WhatsApp", digits, 6.0)
            try:
                _real_press("esc")
                time.sleep(0.15)
                _real_press("esc")
            except Exception:
                pass
            timings_ms["save_ms"] = int((time.monotonic() - _t_save) * 1000)
            if num_err is None and num_rows:
                distinct_num = _wa_filter_rows(num_rows, digits)
                matched = next(iter(distinct_num.values()), "")
                if not matched:
                    # Saved contact rows display the contact's saved name rather than the searched digits
                    for r in num_rows:
                        cand = _row_contact(str(r.get("name") or ""))
                        if cand and "no results" not in cand.lower() and "not found" not in cand.lower():
                            matched = cand
                            break
                if matched:
                    return _result(
                        True,
                        f"WhatsApp contact for {digits} already exists as '{matched}' (verified; no duplicate created)",
                        verified=True,
                        already_exists=True,
                        contact=matched,
                        number=number.strip(),
                        digits=digits,
                        timings_ms=timings_ms,
                    )
            return _result(
                False,
                "could not locate an enabled 'Save' button on contact form",
                verified=False,
                timings_ms=timings_ms,
            )
    timings_ms["save_ms"] = int((time.monotonic() - _t_save) * 1000)
    time.sleep(1.2)

    # 5. Post-save verification via WhatsApp search (never sends any message)
    _t_ver = time.monotonic()
    _, post_rows, post_err = _wa_search_common("WhatsApp", clean_name, 8.0)
    timings_ms["search_verify_ms"] = int((time.monotonic() - _t_ver) * 1000)
    try:
        _real_press("esc")
        time.sleep(0.2)
        _real_press("esc")
    except Exception:
        pass
    if post_err is None:
        distinct_post = _wa_filter_rows(post_rows, clean_name)
        if any(clean_name.lower() in v.lower() for v in distinct_post.values()):
            return _result(
                True,
                f"saved WhatsApp contact '{clean_name}' ({number.strip()}) and verified it in WhatsApp",
                verified=True,
                contact=clean_name,
                number=number.strip(),
                digits=digits,
                timings_ms=timings_ms,
            )

    return _result(
        False,
        f"clicked Save for '{clean_name}' ({number.strip()}) but could not confirm it in WhatsApp search",
        verified=False,
        contact=clean_name,
        number=number.strip(),
        timings_ms=timings_ms,
    )


async def whatsapp_save_contact(
    number: str,
    name: str,
    timeout: float = 25.0,
) -> dict[str, Any]:
    return await _run(_whatsapp_save_contact_sync, number, name, timeout)
