from __future__ import annotations

import ctypes
import time
from ctypes import (
    POINTER,
    Structure,
    Union,
    c_int,
    c_long,
    c_ubyte,
    c_uint,
    c_ulong,
    c_ushort,
    c_void_p,
)
from typing import Any

from .util import fail, ok, require_windows

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
INPUT_KEYBOARD = 1

VK = {
    "ctrl": 0x11,
    "control": 0x11,
    "shift": 0x10,
    "alt": 0x12,
    "win": 0x5B,
    "cmd": 0x5B,
    "super": 0x5B,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "plus": 0xBB,
    "=": 0xBB,
    "minus": 0xBD,
    "-": 0xBD,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
    ";": 0xBA,
    "'": 0xDE,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    "`": 0xC0,
}


class MOUSEINPUT(Structure):
    _fields_ = [
        ("dx", c_long),
        ("dy", c_long),
        ("mouseData", c_ulong),
        ("dwFlags", c_ulong),
        ("time", c_ulong),
        ("dwExtraInfo", POINTER(c_ulong)),
    ]


class KEYBDINPUT(Structure):
    _fields_ = [
        ("wVk", c_ushort),
        ("wScan", c_ushort),
        ("dwFlags", c_ulong),
        ("time", c_ulong),
        ("dwExtraInfo", POINTER(c_ulong)),
    ]


class HARDWAREINPUT(Structure):
    _fields_ = [("uMsg", c_ulong), ("wParamL", c_ushort), ("wParamH", c_ushort)]


class _INPUTUNION(Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(Structure):
    _fields_ = [("type", c_ulong), ("u", _INPUTUNION)]


def _send(events: list[INPUT]) -> int:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendInput.argtypes = [c_uint, POINTER(INPUT), c_int]
    user32.SendInput.restype = c_uint
    array = (INPUT * len(events))(*events)
    sent = user32.SendInput(len(events), array, ctypes.sizeof(INPUT))
    if sent != len(events):
        raise OSError(f"SendInput sent {sent}/{len(events)} events (error {ctypes.get_last_error()})")
    return sent


def _key_event(vk: int, up: bool = False) -> INPUT:
    event = INPUT()
    event.type = INPUT_KEYBOARD
    event.u.ki = KEYBDINPUT(
        wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP if up else 0, time=0, dwExtraInfo=None
    )
    return event


def _unicode_event(char: str, up: bool = False) -> INPUT:
    event = INPUT()
    event.type = INPUT_KEYBOARD
    event.u.ki = KEYBDINPUT(
        wVk=0,
        wScan=ord(char),
        dwFlags=KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0),
        time=0,
        dwExtraInfo=None,
    )
    return event


def _vk_for(token: str) -> int | None:
    lowered = token.strip().lower()
    if not lowered:
        return None
    if lowered in VK:
        return VK[lowered]
    if len(lowered) == 1:
        char = lowered.upper()
        if char.isalnum():
            return ord(char)
        if lowered in VK:
            return VK[lowered]
    if lowered.startswith("f") and lowered[1:].isdigit():
        number = int(lowered[1:])
        if 1 <= number <= 24:
            return 0x70 + number - 1
    return None


def parse_combo(combo: str) -> list[int] | None:
    tokens = [token for token in combo.split("+") if token.strip()]
    if not tokens:
        return None
    keys: list[int] = []
    for token in tokens:
        vk = _vk_for(token)
        if vk is None:
            return None
        keys.append(vk)
    return keys


def press(combo: str) -> int:
    keys = parse_combo(combo)
    if not keys:
        raise ValueError(f"cannot parse key combo {combo!r}")
    events = [_key_event(vk) for vk in keys]
    events += [_key_event(vk, up=True) for vk in reversed(keys)]
    return _send(events)


_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_ABSOLUTE = 0x8000


def _mouse_event(flags: int, x_norm: int, y_norm: int) -> INPUT:
    event = INPUT()
    event.type = 0  # INPUT_MOUSE
    mouse = MOUSEINPUT()
    mouse.dx = x_norm
    mouse.dy = y_norm
    mouse.mouseData = 0
    mouse.dwFlags = flags
    mouse.time = 0
    event.u.mi = mouse
    return event


def mouse_click(x: int, y: int, double: bool = False) -> int:
    """Move the real cursor to (x, y) and left-click there (double if asked)."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    w = user32.GetSystemMetrics(0)
    h = user32.GetSystemMetrics(1)
    if not w or not h:
        raise OSError("GetSystemMetrics returned an empty screen size")
    xn = int(x * 65535 / max(w - 1, 1))
    yn = int(y * 65535 / max(h - 1, 1))
    events = [_mouse_event(_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE, xn, yn)]
    clicks = 2 if double else 1
    for _ in range(clicks):
        events.append(_mouse_event(_MOUSEEVENTF_LEFTDOWN, xn, yn))
        events.append(_mouse_event(_MOUSEEVENTF_LEFTUP, xn, yn))
    return _send(events)


def type_text(text: str) -> int:
    events: list[INPUT] = []
    for char in text:
        events.append(_unicode_event(char))
        events.append(_unicode_event(char, up=True))
    if not events:
        return 0
    return _send(events)


BROWSER_ACTIONS = {
    "new-tab": "ctrl+t",
    "close-tab": "ctrl+w",
    "reopen-tab": "ctrl+shift+t",
    "next-tab": "ctrl+tab",
    "prev-tab": "ctrl+shift+tab",
    "address-bar": "ctrl+l",
    "reload": "ctrl+r",
    "hard-reload": "ctrl+shift+r",
    "back": "alt+left",
    "forward": "alt+right",
    "find": "ctrl+f",
    "zoom-in": "ctrl+plus",
    "zoom-out": "ctrl+minus",
    "zoom-reset": "ctrl+0",
    "incognito": "ctrl+shift+n",
    "history": "ctrl+h",
    "downloads": "ctrl+j",
    "bookmark": "ctrl+d",
    "devtools": "ctrl+shift+i",
    "fullscreen": "f11",
}

YT_ACTIONS = {
    "play-pause": "k",
    "play": "k",
    "pause": "k",
    "next": "shift+n",
    "prev": "shift+p",
    "forward": "l",
    "back": "j",
    "volume-up": "up",
    "volume-down": "down",
    "mute": "m",
    "fullscreen": "f",
    "theater": "t",
    "captions": "c",
    "speed-up": "shift+.",
    "speed-down": "shift+,",
    "stats": "o",
    "miniplayer": "i",
    "seek-start": "home",
    "seek-end": "end",
    "search": "/",
    "seek-5-forward": "right",
    "seek-5-back": "left",
}

MEDIA_KEYS = {
    "play-pause": 0xB3,
    "play": 0xB3,
    "pause": 0xB3,
    "next": 0xB0,
    "prev": 0xB1,
    "stop": 0xB2,
}


def keys(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    if not args:
        return fail("usage: keys COMBO")
    combo = " ".join(args).strip()
    parsed = parse_combo(combo)
    if not parsed:
        return fail(f"cannot parse key combo {combo!r}")
    if ctx.get("dry_run"):
        return ok(f"dry-run: would send {combo}", combo=combo, vk_codes=parsed, dry_run=True)
    try:
        sent = press(combo)
    except (OSError, ValueError) as exc:
        return fail(f"keys {combo} failed: {exc}")
    return ok(f"sent {combo} ({sent} events)", combo=combo, events=sent)


def type_verb(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    if not args:
        return fail("usage: type TEXT")
    text = " ".join(args)
    if ctx.get("dry_run"):
        return ok(f"dry-run: would type {text!r}", text=text, dry_run=True)
    try:
        sent = type_text(text)
    except OSError as exc:
        return fail(f"type failed: {exc}")
    return ok(f"typed {len(text)} characters", text=text, events=sent)


def _action(actions: dict[str, str], label: str, args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    if not args:
        return fail(f"usage: {label} ACTION ({', '.join(sorted(actions))})")
    action = args[0].lower()
    if action not in actions:
        return fail(f"unknown {label} action {action!r}; known: {', '.join(sorted(actions))}")
    combo = actions[action]
    if ctx.get("dry_run"):
        return ok(
            f"dry-run: {label} {action} -> {combo}",
            action=action,
            combo=combo,
            dry_run=True,
        )
    try:
        sent = press(combo)
    except (OSError, ValueError) as exc:
        return fail(f"{label} {action} failed: {exc}")
    return ok(f"{label} {action} sent {combo}", action=action, combo=combo, events=sent)


def browser(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    return _action(BROWSER_ACTIONS, "browser", args, ctx)


def yt(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    return _action(YT_ACTIONS, "yt", args, ctx)


def media(args: list[str], ctx: dict[str, Any]) -> dict[str, Any]:
    guard = require_windows()
    if guard:
        return guard
    if not args:
        return fail("usage: media status|play-pause|play|pause|next|prev")
    action = args[0].lower()
    if action == "status":
        return _media_status()
    if action not in MEDIA_KEYS:
        return fail(f"unknown media action {action!r}")
    if ctx.get("dry_run"):
        return ok(f"dry-run: would send media {action}", action=action, dry_run=True)
    try:
        sent = _send([_key_event(MEDIA_KEYS[action]), _key_event(MEDIA_KEYS[action], up=True)])
    except OSError as exc:
        return fail(f"media {action} failed: {exc}")
    note = " (Windows exposes a single play/pause key)" if action in {"play", "pause"} else ""
    return ok(f"media {action} sent{note}", action=action, events=sent)


MEDIA_PROCESSES = (
    "spotify.exe",
    "vlc.exe",
    "wmplayer.exe",
    "music.ui.exe",
    "groove.exe",
    "foobar2000.exe",
    "mpc-hc64.exe",
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
)


def _media_status() -> dict[str, Any]:
    import psutil
    import win32gui

    playing = []
    for proc in psutil.process_iter(["name"]):
        name = (proc.info.get("name") or "").lower()
        if name in MEDIA_PROCESSES:
            playing.append(name)
    hwnd = win32gui.GetForegroundWindow()
    title = win32gui.GetWindowText(hwnd)
    return ok(
        f"media status (approximate): front window {title!r}; media apps running: "
        f"{', '.join(sorted(set(playing))) or 'none'}",
        title=title,
        media_apps=sorted(set(playing)),
        approximate=True,
    )
