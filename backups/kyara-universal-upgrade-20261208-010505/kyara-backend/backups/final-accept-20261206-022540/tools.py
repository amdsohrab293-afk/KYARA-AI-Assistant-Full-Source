from __future__ import annotations

import asyncio
import hashlib
import json
import random
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from config import settings

import credman
import pc_files

# Successful WhatsApp sends: exact contact+body -> (monotonic ts, result).
# Guards against duplicate messages from retries, repeated tool calls or task
# resumption; failed sends are never recorded, so an explicit retry still works.
_SEND_LEDGER: dict[str, tuple[float, dict[str, Any]]] = {}
_SEND_LEDGER_TTL = 600.0

# Pending contact ambiguity: when several contacts matched a WhatsApp request and
# the user was asked to choose, this holds the candidates plus the exact message
# they wanted, so a short permission reply ("anyone randomly send") can resolve it
# without another model round and without guessing an unrelated contact.
_PENDING_CONTACT_TTL = 900.0
_pending_contact: dict[str, Any] = {}

_RANDOM_PERMISSION_RE = re.compile(
    r"^\s*(?:kya\s*)?(?:pl(?:e|s)\s*)?(?:send\s+)?(?:message\s+)?"
    r"(?:"
    r"(?:any\s?one|whoever|any\s+of\s+them|koi\s*bhi|kisi\s*ko\s*bhi|kisi\s*bhi|jo\s+bhi|koi\s+ek|pehla|first\s+one)"
    r"(?:\s+random(?:ly)?)?"
    r"|random(?:ly)?)"
    r"(?:\s+ko)?\s*"
    r"(?:message\s+|msg\s+)?"
    r"(?:bhej\s?(?:do|na|de|dijiye)|bhejo|send(?:\s+kar\s?do|\s+kar\s?dena)?|kar\s?do|kr\s?do|karo)?"
    r"\s*[.!]?\s*$",
    re.IGNORECASE,
)


def set_pending_contact(query: str, candidates: list[str], message: str) -> None:
    """Record the matching candidates for a WhatsApp request awaiting a choice."""
    clean = sorted({str(c).strip() for c in candidates if str(c).strip()})
    if len(clean) >= 2:
        _pending_contact.clear()
        _pending_contact.update(
            {
                "query": str(query or "").strip(),
                "candidates": clean,
                "message": str(message or ""),
                "ts": time.monotonic(),
            }
        )


def pop_pending_contact() -> dict[str, Any] | None:
    """Return and clear the pending contact choice if it is still fresh."""
    if not _pending_contact:
        return None
    ts = _pending_contact.get("ts") or 0.0
    pending = dict(_pending_contact)
    _pending_contact.clear()
    if time.monotonic() - ts > _PENDING_CONTACT_TTL:
        return None
    return pending


def looks_like_random_permission(text: str) -> bool:
    """True for short replies that grant permission to pick any matching contact."""
    return bool(_RANDOM_PERMISSION_RE.match(text or ""))


def resolve_random_contact() -> str | None:
    """Pick exactly one pending candidate at random, or None without pending state."""
    pending = pop_pending_contact()
    if not pending:
        return None
    return random.choice(pending["candidates"])
from approval import broker as approval_broker
import execution
import learning
import ocr
import policy
import procreg
import screen

PC_SCRIPT = settings.workdir / ".opencode" / "skills" / "pc-control" / "scripts" / "pc.py"
CLOUD_SCRIPT = settings.workdir / ".opencode" / "skills" / "cloud-drive" / "scripts" / "cloud.py"
GMAIL_SCRIPT = settings.workdir / ".opencode" / "skills" / "gmail" / "scripts" / "gmail.py"
TOOL_TIMEOUT = 30.0

READ_ONLY_VERBS = {
    "doctor",
    "battery",
    "volume",
    "brightness",
    "ip",
    "apps",
    "screenshot",
    "clipboard",
    "mic-test",
    "speaker-test",
}

SIDE_EFFECT_VERBS = {
    "app",
    "web",
    "youtube",
    "keys",
    "type",
    "browser",
    "yt",
    "media",
    "notify",
    "say",
}


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any]], Any]
    category: str = policy.SENSITIVE_SIDE_EFFECT
    timeout: float = TOOL_TIMEOUT

    @property
    def argument_sensitive(self) -> bool:
        """True when approval depends on the arguments, not only the tool."""
        return self.name in policy.ARG_SENSITIVE

    @property
    def side_effecting(self) -> bool:
        """True when this tool can require approval.

        Argument-sensitive tools are included: a click on "Pay now" needs
        approval even though the same tool on a plain button does not, so
        advertising them as harmless would be misleading.
        """
        return policy.requires_approval(self.category) or self.argument_sensitive

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass
class ToolResult:
    call_id: str
    name: str
    ok: bool
    content: str
    error: str = ""
    status: str = ""
    verified: str | None = None
    duration_ms: int = 0
    request_id: str = ""

    def as_message(self) -> dict[str, Any]:
        return {"role": "tool", "tool_call_id": self.call_id, "content": self.content}


def _pc(verb: str, args: list[str], timeout: float | None = None) -> dict[str, Any]:
    if not PC_SCRIPT.is_file():
        return {"ok": False, "error": f"pc-control script missing at {PC_SCRIPT}"}
    command = [sys.executable, str(PC_SCRIPT), verb, *args, "--json"]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout or TOOL_TIMEOUT,
            cwd=str(settings.workdir),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"{verb} timed out after {timeout or TOOL_TIMEOUT}s"}
    except OSError as exc:
        return {"ok": False, "error": f"{verb} could not start: {type(exc).__name__}"}
    stdout = (completed.stdout or "").strip()
    if not stdout:
        return {"ok": False, "error": f"{verb} produced no output (exit {completed.returncode})"}
    try:
        return json.loads(stdout)
    except json.JSONDecodeError:
        pass
    for line in reversed(stdout.splitlines()):
        candidate = line.strip()
        if not candidate.startswith("{"):
            continue
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    return {"ok": False, "error": f"{verb} returned non-json output"}


def _cli(script: Path, verb: str, args: list[str]) -> dict[str, Any]:
    """Run a skill CLI verb and return its parsed JSON result."""
    if not script.is_file():
        return {"ok": False, "error": f"skill script missing at {script}"}
    command = [sys.executable, str(script), verb, *args, "--json"]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=TOOL_TIMEOUT,
            cwd=str(settings.workdir),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"{verb} timed out after {TOOL_TIMEOUT}s"}
    except OSError as exc:
        return {"ok": False, "error": f"{verb} could not start: {type(exc).__name__}"}
    stdout = (completed.stdout or "").strip()
    if not stdout:
        return {"ok": False, "error": f"{verb} produced no output (exit {completed.returncode})"}
    try:
        return json.loads(stdout)
    except json.JSONDecodeError:
        pass
    for line in reversed(stdout.splitlines()):
        candidate = line.strip()
        if not candidate.startswith("{"):
            continue
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    return {"ok": False, "error": f"{verb} returned non-json output"}


def _str_list(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    return [str(item) for item in values]


def _handle_pc(verb: str) -> Callable[[dict[str, Any]], Any]:
    defaults = {"volume": ["get"], "brightness": ["get"], "media": ["play"]}
    leading = {"open", "goto", "go", "visit", "launch"}

    def handler(arguments: dict[str, Any]) -> Any:
        if verb == "web":
            url = str(arguments.get("url") or "").strip()
            browser_name = str(arguments.get("browser") or "").strip()
            if url:
                return _browser_open(url, browser_name)
            args = _str_list(arguments.get("args")) or []
            if len(args) > 1 and args[0].strip().lower() in leading:
                args = args[1:]
            if browser_name and args:
                return _browser_open(args[0], browser_name)
            return _pc(verb, args)
        args = _str_list(arguments.get("args")) or list(defaults.get(verb, []))
        return _pc(verb, args)

    return handler


def _open_first(name: str, url: str = "", browser: str = "") -> dict[str, Any]:
    """Installed desktop app first, known website second.

    Budgeted so the whole tool ALWAYS finishes far under the task watchdog
    (90s): the app-open probe gets 20s, the browser fallback is bounded by
    its own timeouts. Worst case is a real error message, never a hang.
    """
    app_name = (name or "").strip()
    if app_name:
        result = _pc("app", ["open", app_name], timeout=20.0)
        if result.get("ok"):
            return result
    if url:
        return _browser_open(url, browser)
    return {
        "ok": False,
        "message": f"{app_name or name} is not installed as a desktop app and no known website was provided",
    }


def _browser_open(url: str, browser_name: str = "") -> dict[str, Any]:
    from adapters import browser as browser_adapter

    target = (url or "").strip()
    if not target:
        return {"ok": False, "message": "no url given"}
    if not target.lower().startswith(("http://", "https://", "about:")):
        target = f"https://{target}"

    chosen_browser = browser_name or "chrome"
    from adapters import managed, tabs

    name = browser_adapter.normalise(chosen_browser) or ""
    if name in managed.PORTS:
        result = tabs.navigate(name, target)
        if not result.get("ok"):
            return {**result, "verified": False, "navigation_verified": False}

        port = int(result.get("port") or managed.PORTS.get(name) or 0)
        pids = managed.owner_pids(port) if port else set()
        focused = False
        window_found = False
        window_title = ""
        window_matched = False
        try:
            w = browser_adapter.find_window(name, target, pids=pids, strict=True) if pids else None
            if w is None:
                w = browser_adapter.find_window(name, target, strict=True)
            if w and w.get("hwnd"):
                window_found = True
                window_title = str(w.get("title") or "")
                page_title = str(result.get("title") or "")
                window_matched = browser_adapter.title_matches(window_title, page_title)
                if window_matched:
                    focused = browser_adapter.focus_window(w["hwnd"])
        except Exception:
            pass

        label = result.get("label") or name
        final_url = str(result.get("url") or target)
        front = browser_adapter.foreground()
        if window_matched:
            msg = f"opened {final_url} in the Kyara-managed {label} session"
            if focused:
                msg += " and brought its window to front"
            else:
                msg += (
                    f" but could not raise it above {front.get('title', '')[:40] or 'the current window'}"
                )
        else:
            msg = (
                f"navigated the Kyara-managed {label} session to {final_url}, "
                "but no window showing that page could be confirmed on screen"
            )
        return {
            **result,
            "verified": bool(window_matched),
            "navigation_verified": True,
            "window_verified": bool(window_matched),
            "focused": focused,
            "window_found": window_found,
            "foreground_hwnd": front.get("hwnd"),
            "foreground_pid": front.get("pid"),
            "foreground_title": front.get("title"),
            "message": msg,
        }
    return browser_adapter.open_url(target, browser_name or None)


def _youtube_media(action: str, value: float = 10, browser: str = "chrome") -> dict[str, Any]:
    from adapters import youtube_media

    verb = (action or "").strip().lower()
    if verb in {"state", "status", "position"}:
        return youtube_media.state(browser)
    if verb in {"skip", "skip_ad", "skip_ads"}:
        return youtube_media.skip_ad(browser=browser)
    if verb in {"forward", "seek_forward", "ahead"}:
        return youtube_media.seek(abs(value) or 10, browser)
    if verb in {"back", "backward", "seek_back", "behind"}:
        return youtube_media.seek(-(abs(value) or 10), browser)
    if verb == "seek":
        return youtube_media.seek(value, browser)
    if verb in {"pause"}:
        return youtube_media.pause(browser)
    if verb in {"resume", "play"}:
        return youtube_media.resume(browser)
    if verb in {"mute"}:
        return youtube_media.mute(browser)
    if verb in {"unmute"}:
        return youtube_media.unmute(browser)
    if verb in {"volume", "set_volume"}:
        return youtube_media.volume(int(value), browser)
    return {"ok": False, "message": f"unknown media action {action!r}"}


def _youtube_play_managed(query: str, browser: str = "edge", delegate: bool = False) -> dict[str, Any]:
    """Play a video inside the Kyara-managed session so media control can reach it.

    ``delegate=True`` (user left the pick to Kyara) accepts the top-ranked
    result instead of asking, and tries bounded fallback queries when the
    first search comes back empty or irrelevant.
    """
    import time

    from adapters import managed as managed_adapter
    from adapters import tabs, youtube_media

    title = (query or "").strip()
    if not title:
        return {"ok": False, "message": "a song or video title is required"}
    name = managed_adapter.browser_adapter.normalise(browser) or ""
    if name not in managed_adapter.PORTS:
        return {"ok": False, "message": f"unknown browser {browser!r}"}
    if not managed_adapter._port_open(managed_adapter.PORTS[name]):
        # No debug-enabled session: auto-launch the dedicated Kyara profile
        # instead of giving up (ads would otherwise need manual skipping).
        att = managed_adapter.attach(name)
        if not att.get("ok"):
            return {"ok": False, "message": att.get("message") or f"could not start the managed {name} session"}
    try:
        import apps_auto

        pick = apps_auto.resolve_pick(title, delegate=delegate)
    except Exception as exc:
        return {"ok": False, "message": f"could not resolve {title!r}: {exc}"}
    if not pick.get("ok") and delegate:
        # Bounded fallbacks for delegated moods: alternate phrasings that keep
        # the mood but change the search shape. Never escalates to a broader
        # unrelated pick without evidence the first search simply had no hits.
        for fallback in (f"{title} playlist", f"best {title}", "relaxing music"):
            if fallback == title:
                continue
            pick = apps_auto.resolve_pick(fallback, delegate=True)
            if pick.get("ok"):
                title = fallback
                break
    if not pick.get("ok"):
        cands = pick.get("candidates") or []
        if pick.get("ambiguous"):
            return {
                "ok": False,
                "ambiguous": True,
                "message": pick.get("message") or "multiple videos match — please pick one",
                "candidates": cands,
            }
        return {"ok": False, "message": pick.get("reason") or f"no YouTube result found for {title!r}", "candidates": cands}
    video_id = str(pick["video_id"])
    url = f"https://www.youtube.com/watch?v={video_id}"
    nav = tabs.navigate(name, url)
    if not nav.get("ok"):
        return {"ok": False, "message": str(nav.get("message") or "navigation failed")}
    deadline = time.monotonic() + 20.0
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        last = youtube_media.state(name)
        if last.get("ok"):
            _, no_ads = apps_auto._clean_query(title)
            played = str(pick.get("video_title") or title)
            note = " — ad-skip watch is active; skippable ads will be clicked automatically" if no_ads else ""
            return {
                "ok": True,
                "message": f"playing {played}{note}",
                "query": title,
                "video": video_id,
                "url": url,
                "browser": name,
                "managed": True,
                "verified": "player-state",
                "state": last,
            }
        time.sleep(0.8)
    return {
        "ok": False,
        "message": f"opened {url} but the player did not report a state",
        "video": video_id,
        "url": url,
    }


async def _learn(
    action: str,
    rule_id: str = "",
    mistake: str = "",
    correct: str = "",
    trigger: str = "",
    rule_action: str = "",
) -> dict[str, Any]:
    """Manage persistent correction rules."""
    import learning

    def _pick(hint: str) -> tuple[str, str]:
        """Resolve a rule id from an explicit id, a text hint, or the only rule."""
        hint = (hint or "").strip()
        if not hint:
            return "", "a rule_id or a hint is required"
        if hint in learning.store._data:
            return hint, ""
        low = hint.lower()
        hits = [
            rid
            for rid, rule in learning.store._data.items()
            if low in f"{rule.get('trigger', '')} {rule.get('mistake', '')} {rule.get('correct', '')}".lower()
        ]
        if len(hits) == 1:
            return hits[0], ""
        if len(hits) > 1:
            return "", f"{len(hits)} rules match {hint!r}; please name the rule id"
        words = {w for w in re.findall(r"[a-z0-9]+", low) if len(w) > 2}
        scored: list[tuple[int, str]] = []
        for rid, rule in learning.store._data.items():
            hay = set(
                re.findall(
                    r"[a-z0-9]+",
                    f"{rule.get('trigger', '')} {rule.get('mistake', '')} {rule.get('correct', '')}".lower(),
                )
            )
            score = len(words & hay)
            if score:
                scored.append((score, rid))
        if scored:
            scored.sort(reverse=True)
            if len(scored) == 1 or scored[0][0] > scored[1][0]:
                return scored[0][1], ""
            return "", f"{len(scored)} rules match {hint!r}; please name the rule id"
        if len(learning.store._data) == 1:
            return next(iter(learning.store._data)), ""
        if re.search(r"\b(?:is|this|ye|yahi|same)\s+rule\b", low):
            newest = max(
                learning.store._data.items(),
                key=lambda kv: float(kv[1].get("updated") or kv[1].get("created") or 0),
            )
            return newest[0], ""
        return "", f"no saved rule matches {hint!r}"

    verb = (action or "").strip().lower()
    if verb in ("list", "show", ""):
        rules = await learning.store.all()
        if not rules:
            return {"ok": True, "message": "no saved correction rules", "rules": []}
        lines = [
            f"{r['id']}: {r.get('correct', '')[:80]}" + ("" if r.get("active", True) else " [disabled]")
            for r in rules
        ]
        return {"ok": True, "message": "; ".join(lines), "rules": rules}
    if verb == "active":
        rules = await learning.store.active()
        if not rules:
            return {"ok": True, "message": "no active correction rules", "rules": []}
        lines = [f"{r['id']}: {r.get('correct', '')[:80]}" for r in rules]
        return {"ok": True, "message": "; ".join(lines), "rules": rules}
    if verb == "add":
        if not correct:
            return {"ok": False, "message": "a correction needs the correct behaviour"}
        if learning.is_temporary(mistake or correct):
            return {
                "ok": False,
                "message": "that sounds temporary, so it was not saved as a permanent rule",
                "saved": False,
            }
        return await learning.store.add(mistake, correct, trigger, action=rule_action)
    if verb == "update":
        rid, problem = _pick(rule_id)
        if problem:
            return {"ok": False, "message": problem}
        fields: dict[str, Any] = {}
        if mistake:
            fields["mistake"] = mistake
        if correct:
            fields["correct"] = correct
        if trigger:
            fields["trigger"] = trigger
        if not fields:
            return {"ok": False, "message": "nothing to update"}
        return await learning.store.update(rid, **fields)
    if verb == "disable":
        rid, problem = _pick(rule_id)
        if problem:
            return {"ok": False, "message": problem}
        return await learning.store.disable(rid)
    if verb == "enable":
        rid, problem = _pick(rule_id)
        if problem:
            return {"ok": False, "message": problem}
        return await learning.store.enable(rid)
    if verb in ("delete", "forget"):
        rid, problem = _pick(rule_id)
        if problem:
            return {"ok": False, "message": problem}
        return await learning.store.delete(rid)
    if verb == "match":
        return await learning.store.match(mistake or correct)
    return {"ok": False, "message": f"unknown learn action {action!r}"}


def _browser_control(action: str, browser: str, target: str, engine: str = "google") -> dict[str, Any]:
    from adapters import tabs

    verb = (action or "").strip().lower()
    if verb in {"status", "sessions"}:
        from adapters import managed

        return managed.status(browser)
    if verb in {"tabs", "list", "list_tabs"}:
        return tabs.list_tabs(browser)
    if verb in {"read", "info", "title"}:
        return tabs.read(browser, target or None)
    if verb in {"navigate", "goto", "open"}:
        if not target:
            return {"ok": False, "message": "a url is required to navigate"}
        return tabs.navigate(browser, target)
    if verb in {"new_tab", "tab"}:
        return tabs.new_tab(browser, target or "about:blank")
    if verb in {"switch", "switch_tab", "activate"}:
        if not target:
            return {"ok": False, "message": "a tab index or title is required"}
        return tabs.switch_tab(browser, target)
    if verb in {"close", "close_tab"}:
        return tabs.close_tab(browser, target or None)
    if verb in {"next_tab", "tab_next"}:
        return tabs.step_tab(browser, 1)
    if verb in {"prev_tab", "previous_tab", "tab_prev"}:
        return tabs.step_tab(browser, -1)
    if verb in {"back"}:
        return tabs.back(browser)
    if verb in {"forward"}:
        return tabs.forward(browser)
    if verb in {"refresh", "reload"}:
        return tabs.refresh(browser)
    if verb in {"search"}:
        if not target:
            return {"ok": False, "message": "a search query is required"}
        return tabs.search(browser, target, engine)
    return {"ok": False, "message": f"unknown browser action {action!r}"}


_CONTACT_FILLER_RE = re.compile(
    r"^\s*(?:(?:the|a)\s+)?(?:whatsapp\s+)?contact\s+(?:named|called)\s+(.+?)\s*[.!]?\s*$",
    re.IGNORECASE,
)


def _clean_contact(raw: str) -> str:
    """Extract the actual contact name from a model-supplied contact argument.

    Models sometimes pass the user's whole phrase ("the WhatsApp contact named
    Sohrab.") instead of the bare name, which breaks search and header
    verification. Strips exact filler patterns only; real names pass through.
    """
    name = (raw or "").strip().strip("\"'").rstrip(".").strip()
    m = _CONTACT_FILLER_RE.match(name)
    if m:
        name = m.group(1).strip()
    return name


def _whatsapp(contact: str, message: str, send: bool) -> dict[str, Any]:
    from adapters import whatsapp

    ready = whatsapp.open_web()
    if not ready.get("ok"):
        return {"ok": False, "message": ready.get("message", "WhatsApp unavailable")}
    picked = whatsapp.select_contact(contact)
    if not picked.get("ok"):
        return {"ok": False, "message": picked.get("message"), "contact": contact}
    typed = whatsapp.compose(message)
    if not typed.get("ok"):
        return {"ok": False, "message": typed.get("message"), "contact": contact}
    if not send:
        return {
            "ok": True,
            "message": f"message typed for {picked.get('contact')} but not sent",
            "contact": picked.get("contact"),
            "sent": False,
        }
    delivered = whatsapp.send()
    return {
        "ok": bool(delivered.get("ok")),
        "message": delivered.get("message"),
        "contact": picked.get("contact"),
        "sent": bool(delivered.get("ok")),
    }


_UIA_WORKER_LOCK = threading.Lock()  # serializes UIA subprocess calls
_INSPECT_ACTIONS = {"windows", "win_controls", "screen_understand", "win_locate"}
_INSPECT_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_INSPECT_CACHE_TTL = 2.5


def _uia_subprocess(payload: dict[str, Any], timeout: float = 75.0) -> dict[str, Any]:
    """Run UI automation in a child process so a native crash cannot kill the server.

    A persistent warm worker was tried (uia_run.py --serve) but the UIA/COM stack
    crashes natively on the second action in one process on this machine, so the
    one-shot spawn stays: ~5s of import overhead per call buys crash isolation.
    """
    action_name = str(payload.get("action") or "")
    cache_key = ""
    if action_name in _INSPECT_ACTIONS:
        cache_key = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        cached = _INSPECT_CACHE.get(cache_key)
        if cached and (time.monotonic() - cached[0]) <= _INSPECT_CACHE_TTL:
            out_cached = dict(cached[1])
            out_cached["_cached"] = True
            return out_cached
    else:
        _INSPECT_CACHE.clear()
    script = str(Path(__file__).with_name("uia_run.py"))
    _t0 = time.monotonic()
    try:
        with _UIA_WORKER_LOCK:
            proc = subprocess.Popen(
                [sys.executable, script, json.dumps(payload)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            procreg.add(proc)
            try:
                out, err = proc.communicate(timeout=timeout)
                ret = proc.returncode
            except subprocess.TimeoutExpired:
                procreg.remove(proc)
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                return {"ok": False, "message": f"automation timed out after {timeout}s", "_timing": {"worker_ms": int((time.monotonic() - _t0) * 1000)}}
            finally:
                procreg.remove(proc)
    except OSError as exc:
        return {"ok": False, "message": f"could not start automation: {exc}", "_timing": {"worker_ms": int((time.monotonic() - _t0) * 1000)}}
    spawn_ms = int((time.monotonic() - _t0) * 1000)
    if ret != 0 and not (out or b"").strip():
        return {"ok": False, "message": f"automation worker failed (exit {ret}): {err.decode('utf-8', 'replace')[:160]}", "_timing": {"worker_ms": spawn_ms}}
    for line in reversed(out.decode("utf-8", "replace").splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            result = json.loads(line)
            if isinstance(result, dict):
                prev = result.get("_timing")
                result = {**result, "_timing": {**(prev or {}), "worker_ms": spawn_ms}}
                if cache_key and result.get("ok"):
                    _INSPECT_CACHE[cache_key] = (time.monotonic(), dict(result))
            return result
        except json.JSONDecodeError:
            continue
    detail = (err or b"").decode("utf-8", "replace").strip()[-200:]
    return {
        "ok": False,
        "message": f"automation failed (exit {ret}): {detail or 'no output'}",
        "exit_code": ret,
        "_timing": {"worker_ms": spawn_ms},
    }


def _auto(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Sync bridge: the executor runs handlers in a worker thread."""
    import asyncio

    import uia

    def text(key: str, default: str = "") -> str:
        value = arguments.get(key)
        return default if value is None else str(value)

    def number(key: str, default: float) -> float:
        try:
            return float(arguments.get(key, default))
        except (TypeError, ValueError):
            return default

    def integer(key: str, default: int) -> int:
        try:
            return int(arguments.get(key, default))
        except (TypeError, ValueError):
            return default

    verb_args = _str_list(arguments.get("args"))
    target = verb_args[1] if len(verb_args) > 1 else (verb_args[0] if verb_args else "")

    async def dispatch() -> dict[str, Any]:
        if name == "pc_api_list":
            import api_hub_core

            return api_hub_core.snapshot()
        if name == "pc_api_call":
            import api_hub_core

            params = arguments.get("params")
            return api_hub_core.call(
                text("provider"),
                text("endpoint"),
                params if isinstance(params, dict) else {},
            )
        if name == "pc_win_list":
            return _uia_subprocess({"action": "windows", "limit": integer("limit", 40)})
        if name == "pc_win_focus":
            return _uia_subprocess({"action": "win_focus", "title": text("title"), "timeout": number("timeout", 8.0)})
        if name == "pc_win_inspect":
            return _uia_subprocess(
                {
                    "action": "win_controls",
                    "title": text("title"),
                    "depth": integer("depth", 3),
                    "limit": integer("limit", 60),
                }
            )
        if name == "pc_win_click":
            return _uia_subprocess(
                {"action": "win_click", "title": text("title"), "name": text("name"), "kind": text("kind")}
            )
        if name == "pc_win_locate":
            return _uia_subprocess(
                {
                    "action": "win_locate",
                    "title": text("title"),
                    "name": text("name"),
                    "kind": text("kind"),
                    "limit": integer("limit", 20),
                }
            )
        if name == "pc_screen_understand":
            return _uia_subprocess(
                {
                    "action": "screen_understand",
                    "title": text("title"),
                    "depth": integer("depth", 3),
                    "limit": integer("limit", 60),
                    "ocr": bool(arguments.get("ocr")),
                },
                timeout=150.0,
            )
        if name == "pc_screen_vision":
            import base64
            import orchestrator as _orch
            question = text("question") or "Describe all visible UI controls, fields, buttons, text, and approximate coordinates."
            title_hint = text("title")
            import inspect
            shot = REGISTRY["pc_screenshot"].handler({})
            if inspect.isawaitable(shot):
                shot = await shot
            img_b64 = ""
            shot_path = str(shot.get("path") or "") if isinstance(shot, dict) else ""
            if shot_path:
                try:
                    img_b64 = base64.b64encode(Path(shot_path).read_bytes()).decode("ascii")
                except Exception:
                    img_b64 = ""
            if img_b64:
                vis = await _orch.orchestrator.complete_vision(question, img_b64, max_tokens=512)
                if vis.get("reply") and not vis.get("error"):
                    return {"ok": True, "mode": "vision", "model": vis.get("model"), "analysis": vis["reply"], "screenshot": shot_path}
            # Graceful fallback to UIA + local OCR when vision model is unavailable
            fb = _uia_subprocess(
                {"action": "screen_understand", "title": title_hint, "depth": 4, "limit": 80, "ocr": True},
                timeout=60.0,
            )
            if isinstance(fb, dict):
                fb.setdefault("mode", "uia_ocr_fallback")
                if shot_path:
                    fb["screenshot"] = shot_path
            return fb
        if name == "pc_media_understand":
            import base64
            import orchestrator as _orch
            media_path = Path(text("path"))
            question = text("question") or "Describe and summarize the contents of this audio/video file accurately."
            supported = {
                ".mp3": "audio/mp3", ".wav": "audio/wav", ".ogg": "audio/ogg",
                ".m4a": "audio/mp4", ".aac": "audio/aac", ".flac": "audio/flac",
                ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
            }
            if not media_path.is_file():
                return {"ok": False, "error": f"media file not found: {media_path}"}
            mime = supported.get(media_path.suffix.lower())
            if not mime:
                return {"ok": False, "error": f"unsupported media format {media_path.suffix!r}; supported: {sorted(supported)}"}
            size_bytes = media_path.stat().st_size
            if size_bytes > 15 * 1024 * 1024:
                return {"ok": False, "error": f"media file too large ({size_bytes} bytes > 15 MB inline limit)"}
            b64 = base64.b64encode(media_path.read_bytes()).decode("ascii")
            res = await _orch.orchestrator.complete_media(question, b64, mime, max_tokens=512)
            if res.get("error") or not res.get("reply"):
                return {"ok": False, "error": res.get("error") or "media analysis unavailable", "mime_type": mime}
            return {"ok": True, "mode": "gemini_media", "model": res.get("model"), "mime_type": mime, "analysis": res["reply"]}
        if name == "pc_ocr_status":
            return ocr.status()
        if name == "pc_win_type":
            return _uia_subprocess(
                {"action": "win_type", "title": text("title"), "text": text("text"), "name": text("name")}
            )
        if name == "pc_win_keys":
            return _uia_subprocess({"action": "win_keys", "title": text("title"), "keys": text("keys")})
        if name == "pc_win_read":
            return _uia_subprocess(
                {"action": "win_read", "title": text("title"), "limit": integer("limit", 40)}
            )
        if name == "pc_win_wait":
            control = text("name") or None
            return _uia_subprocess(
                {
                    "action": "win_wait",
                    "title": text("title"),
                    "name": control or "",
                    "timeout": number("timeout", uia.DEFAULT_TIMEOUT),
                }
            )
        if name == "pc_scroll":
            return _uia_subprocess(
                {
                    "action": "scroll",
                    "title": text("title"),
                    "direction": text("direction", "down") or "down",
                    "steps": integer("steps", 3),
                    "delay": number("delay", 0.6),
                },
                timeout=45.0,
            )
        if name == "pc_explorer":
            return await uia.explorer_open(target or "downloads")
        if name.startswith("pc_file_"):
            return await asyncio.to_thread(pc_files.handle, name, arguments)
        if name.startswith("pc_cred_"):
            return await asyncio.to_thread(credman.handle, name, arguments)
        if name == "pc_os_version":
            return await uia.windows_version()
        if name == "pc_youtube_play":
            delegate = bool(arguments.get("delegate"))
            managed = await asyncio.to_thread(
                _youtube_play_managed, text("query"), text("browser", "edge") or "edge", delegate
            )
            if managed.get("ok"):
                # Verified playback: run the bounded ad-skip watcher in THIS
                # (backend) process so it survives the tool call.
                try:
                    import apps_auto as _aa

                    started = _aa._start_ad_watch()
                    managed["ad_watch"] = "already running" if not started else "started"
                except Exception:
                    managed["ad_watch"] = "unavailable"
                return managed
            if managed.get("ambiguous") or managed.get("candidates"):
                # Never fall back to the blind legacy play: an unresolved or
                # ambiguous song must be surfaced, not guessed.
                return managed
            return _uia_subprocess(
                {"action": "youtube_play", "query": text("query"), "browser": text("browser")},
                timeout=75.0,
            )
        if name == "pc_open_url":
            return await asyncio.to_thread(
                _browser_open, text("url") or " ".join(arguments.get("args") or []), text("browser")
            )
        if name == "pc_open_first":
            return await asyncio.to_thread(
                _open_first, text("name"), text("url"), text("browser")
            )
        if name == "pc_settings":
            return _uia_subprocess({"action": "settings", "page": text("page")})
        if name == "pc_system":
            return _uia_subprocess(
                {
                    "action": "system",
                    "system_action": text("action"),
                    "level": arguments.get("level"),
                    "state": text("state"),
                }
            )
        if name == "pc_youtube_media":
            return await asyncio.to_thread(
                _youtube_media, text("action"), number("value", 10), text("browser", "chrome") or "chrome"
            )
        if name == "pc_browser":
            return await asyncio.to_thread(
                _browser_control,
                text("action"),
                text("browser", "chrome") or "chrome",
                text("target"),
                text("engine", "google") or "google",
            )
        if name == "pc_whatsapp_compose":
            return _uia_subprocess(
                {
                    "action": "whatsapp_compose",
                    "contact": _clean_contact(text("contact")),
                    "message": text("message"),
                    "send": False,
                    "timeout": number("timeout", 40.0),
                }
            )
        if name == "pc_whatsapp_send":
            contact_arg = _clean_contact(text("contact"))
            message_arg = text("message")
            if looks_like_random_permission(contact_arg):
                pending = pop_pending_contact()
                if pending is None:
                    return {
                        "ok": False,
                        "message": (
                            "there is no pending contact choice to apply that to — "
                            "tell me the contact name to message"
                        ),
                        "contact": contact_arg,
                    }
                contact_arg = random.choice(pending["candidates"])
                if not message_arg.strip():
                    message_arg = pending.get("message") or ""
            dedupe_key = hashlib.sha256(
                f"{(contact_arg or '').strip().lower()}\x00{(message_arg or '').strip()}".encode("utf-8")
            ).hexdigest()
            now_s = time.monotonic()
            for stale in [k for k, (ts, _) in _SEND_LEDGER.items() if now_s - ts > _SEND_LEDGER_TTL]:
                _SEND_LEDGER.pop(stale, None)
            prior = _SEND_LEDGER.get(dedupe_key)
            if prior is not None:
                already = dict(prior[1])
                already["already_sent"] = True
                already["message"] = (
                    "your earlier send attempt may have already reached this chat, so I did not "
                    "send it again — please check the conversation"
                    if already.get("uncertain")
                    else "this exact message was already sent to this contact recently; not sending it again"
                )
                return already
            outcome_send = _uia_subprocess(
                {
                    "action": "whatsapp_compose",
                    "contact": contact_arg,
                    "message": message_arg,
                    "send": True,
                    "timeout": number("timeout", 40.0),
                }
            )
            try:
                payload_send = outcome_send if isinstance(outcome_send, dict) else json.loads(str(outcome_send))
            except Exception:
                payload_send = {}
            if payload_send.get("ok") and payload_send.get("sent"):
                _SEND_LEDGER[dedupe_key] = (now_s, payload_send)
            elif payload_send.get("ok") is False:
                candidates_amb = payload_send.get("candidates") or []
                if candidates_amb:
                    set_pending_contact(contact_arg, candidates_amb, message_arg)
                elif not payload_send.get("step") or payload_send.get("uncertain"):
                    # No step means the failure came from the send/verify stage,
                    # after the message may already have gone out; an explicit
                    # "uncertain" flag says the same thing. Record the attempt so
                    # a retry never duplicates it.
                    _SEND_LEDGER[dedupe_key] = (
                        now_s,
                        {**payload_send, "uncertain": True, "contact": contact_arg},
                    )
            return outcome_send
        if name == "pc_whatsapp_menu":
            return _uia_subprocess(
                {
                    "action": "whatsapp_menu",
                    "contact": text("contact"),
                    "timeout": number("timeout", 40.0),
                }
            )
        if name == "pc_whatsapp_search":
            return _uia_subprocess(
                {
                    "action": "whatsapp_search",
                    "query": text("query"),
                    "open_chat": bool(arguments.get("open_chat", False)),
                    "timeout": number("timeout", 40.0),
                }
            )
        if name == "pc_whatsapp_save_contact":
            num = text("number")
            cname = text("name")
            if not num or not cname:
                raise ValueError("pc_whatsapp_save_contact requires both 'number' and 'name'")
            return _uia_subprocess(
                {
                    "action": "whatsapp_save_contact",
                    "number": num,
                    "name": cname,
                    "timeout": number("timeout", 55.0),
                },
                timeout=85.0,
            )
        if name == "pc_app_focus":
            return _uia_subprocess({"action": "win_focus", "title": text("title"), "timeout": number("timeout", 8.0)})
        if name == "pc_win_controls":
            return _uia_subprocess(
                {
                    "action": "win_controls",
                    "title": text("title"),
                    "depth": integer("depth", 3),
                    "limit": integer("limit", 60),
                    "timeout": number("timeout", 8.0),
                }
            )
        if name == "pc_task_run":
            import tasks

            return await tasks.run(arguments.get("tasks") or [])
        if name == "pc_mouse":
            return _uia_subprocess(
                {
                    "action": "mouse",
                    "mouse": text("action"),
                    "x": arguments.get("x"),
                    "y": arguments.get("y"),
                    "amount": integer("amount", 3),
                    "to_x": arguments.get("to_x"),
                    "to_y": arguments.get("to_y"),
                    "window": text("window"),
                    "expect_hwnd": arguments.get("expect_hwnd"),
                    "expect_rect": arguments.get("expect_rect"),
                    "tolerance": integer("tolerance", 8),
                }
            )
        if name == "pc_window":
            action = text("action")
            if action == "active":
                return _uia_subprocess({"action": "active_window"})
            if action == "running":
                from adapters import desktop

                return await desktop.running(text("title"))
            if action == "switch":
                from adapters import desktop

                return await desktop.switch_to(text("title"))
            return _uia_subprocess(
                {"action": "window_state", "title": text("title"), "state": action}
            )
        if name == "pc_gmail_login":
            import gmail_login

            payload = await asyncio.to_thread(gmail_login.run, float(arguments.get("timeout") or 60.0))
            return json.dumps(payload), payload.get("ok", False), payload.get("ok", False)
        if name == "pc_click_ui":
            return await uia.click_ui(
                text("description"),
                text("action", "click") or "click",
                text("window", ""),
                number("timeout", 12.0),
            )
        if name == "pc_explorer_nav":
            from adapters import desktop

            return await desktop.explorer(
                text("action"), text("target"), number("timeout", desktop.DEFAULT_TIMEOUT)
            )
        if name == "pc_learn":
            import learning

            return await _learn(
                text("action"),
                text("rule_id"),
                text("mistake"),
                text("correct"),
                text("trigger"),
                text("rule_action"),
            )
        return {"ok": False, "message": f"unknown automation tool {name}"}

    try:
        return asyncio.run(dispatch())
    except Exception as exc:
        return {"ok": False, "message": f"{type(exc).__name__}: {exc}"}


def _build() -> dict[str, ToolSpec]:
    specs: dict[str, ToolSpec] = {}

    def add(
        name: str,
        description: str,
        verb: str,
        properties: dict[str, Any] | None = None,
        required: list[str] | None = None,
    ) -> None:
        specs[name] = ToolSpec(
            name=name,
            description=description,
            parameters={
                "type": "object",
                "properties": (
                    properties
                    if properties is not None
                    else {
                        "args": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Verb arguments, e.g. ['get'] or ['set', '50'].",
                        }
                    }
                ),
                "required": required or [],
                "additionalProperties": False,
            },
            handler=_handle_pc(verb),
            category=policy.classify(name, verb),
        )

    add("pc_doctor", "Report which PC control features work on this machine.", "doctor")
    add("pc_battery", "Read battery level and charging state.", "battery")
    add("pc_volume", "Read the current system volume level.", "volume")
    add("pc_brightness", "Read the current display brightness.", "brightness")
    add("pc_ip", "Read local and public IP addresses.", "ip")
    add("pc_apps", "List installed applications that can be launched.", "apps")
    add("pc_screenshot", "Capture a screenshot and return its file path.", "screenshot")
    add("pc_clipboard", "Read the current clipboard text.", "clipboard")
    add(
        "pc_open_app",
        "Open an installed application by name on this PC.",
        "app",
        {
            "args": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Verb arguments, e.g. ['open', 'notepad'].",
            }
        },
        ["args"],
    )
    add(
        "pc_open_url",
        "Open a website in a specific browser (chrome, edge or brave).",
        "web",
        {
            "url": {"type": "string", "description": "URL to open."},
            "browser": {
                "type": "string",
                "description": "Browser to use: chrome, edge or brave. Omit for the default browser.",
            },
            "args": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Legacy verb arguments, e.g. ['open', 'https://example.com'].",
            },
        },
        [],
    )
    add(
        "pc_youtube",
        "Open YouTube or search YouTube for a query.",
        "youtube",
        {
            "args": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Verb arguments, e.g. ['search', 'lofi beats'].",
            }
        },
        ["args"],
    )
    add(
        "pc_media",
        "Control media playback: play, pause, next, previous.",
        "media",
        {
            "args": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Verb arguments, e.g. ['play'] or ['next'].",
            }
        },
        ["args"],
    )
    add(
        "pc_notify",
        "Show a desktop notification.",
        "notify",
        {
            "args": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Verb arguments, e.g. ['Kyara', 'Task finished'].",
            }
        },
        ["args"],
    )
    def add_cli(
        name: str,
        description: str,
        script: Path,
        verb: str,
        side_effecting: bool,
        properties: dict[str, Any] | None = None,
        required: list[str] | None = None,
    ) -> None:
        specs[name] = ToolSpec(
            name=name,
            description=description,
            parameters={
                "type": "object",
                "properties": properties or {},
                "required": required or [],
                "additionalProperties": False,
            },
            handler=lambda arguments: _cli(script, verb, _str_list(arguments.get("args"))),
            category=policy.classify(name, verb),
        )

    args_schema = {
        "args": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Verb arguments passed to the skill CLI.",
        }
    }

    add_cli(
        "cloud_status",
        "Report cloud-drive readiness: rclone presence, configured remotes and auth state.",
        CLOUD_SCRIPT,
        "doctor",
        False,
    )
    add_cli(
        "cloud_ls",
        "List files in a cloud-drive remote path.",
        CLOUD_SCRIPT,
        "files",
        False,
        args_schema,
        ["args"],
    )
    add_cli(
        "cloud_push",
        "Upload a local file or folder to a cloud-drive remote.",
        CLOUD_SCRIPT,
        "files",
        True,
        args_schema,
        ["args"],
    )
    add_cli(
        "cloud_pull",
        "Download a file or folder from a cloud-drive remote to local disk.",
        CLOUD_SCRIPT,
        "files",
        True,
        args_schema,
        ["args"],
    )
    add_cli(
        "cloud_sheets_export",
        "Export a Google Sheet to a local file.",
        CLOUD_SCRIPT,
        "sheets",
        True,
        args_schema,
        ["args"],
    )
    add_cli(
        "cloud_sheets_upload",
        "Upload a local file into a Google Sheet.",
        CLOUD_SCRIPT,
        "sheets",
        True,
        args_schema,
        ["args"],
    )
    add_cli(
        "cloud_sheets_list",
        "List the worksheets inside a Google Sheet.",
        CLOUD_SCRIPT,
        "sheets",
        False,
        args_schema,
        ["args"],
    )
    add_cli(
        "gmail_list",
        "List recent Gmail messages in the inbox.",
        GMAIL_SCRIPT,
        "messages",
        False,
        args_schema,
        ["args"],
    )
    add_cli(
        "gmail_search",
        "Search Gmail with a query string.",
        GMAIL_SCRIPT,
        "messages",
        False,
        args_schema,
        ["args"],
    )
    add_cli(
        "gmail_read",
        "Read a single Gmail message by id.",
        GMAIL_SCRIPT,
        "messages",
        False,
        args_schema,
        ["args"],
    )
    add_cli(
        "gmail_draft",
        "Create a Gmail draft without sending it.",
        GMAIL_SCRIPT,
        "compose",
        True,
        args_schema,
        ["args"],
    )
    add_cli(
        "gmail_send",
        "Send an email through Gmail.",
        GMAIL_SCRIPT,
        "compose",
        True,
        args_schema,
        ["args"],
    )
    def add_auto(
        name: str,
        description: str,
        side_effecting: bool,
        properties: dict[str, Any] | None = None,
        required: list[str] | None = None,
        timeout: float | None = None,
    ) -> None:
        specs[name] = ToolSpec(
            name=name,
            description=description,
            parameters={
                "type": "object",
                "properties": properties or {},
                "required": required or [],
                "additionalProperties": False,
            },
            handler=lambda arguments: _auto(name, arguments),
            category=policy.classify(name),
            **({"timeout": timeout} if timeout else {}),
        )

    str_prop = {"type": "string"}
    add_auto("pc_win_list", "List visible top-level windows with titles and process ids.", False)
    add_auto(
        "pc_win_focus",
        "Bring a window to the foreground by (partial) title.",
        False,
        {"title": {**str_prop, "description": "Part of the window title."}},
        ["title"],
    )
    add_auto(
        "pc_win_inspect",
        "List named controls inside a window so they can be clicked or typed into.",
        False,
        {
            "title": {**str_prop, "description": "Part of the window title."},
            "depth": {"type": "integer", "description": "Tree depth, 1-6."},
            "limit": {"type": "integer", "description": "Maximum controls to return."},
        },
        ["title"],
    )
    add_auto(
        "pc_win_locate",
        "Locate a control by name and return its screen rectangle and centre point.",
        False,
        {
            "title": {**str_prop, "description": "Part of the window title."},
            "name": {**str_prop, "description": "Control name or label to locate."},
            "kind": {**str_prop, "description": "Optional control type filter, e.g. Button."},
            "limit": {"type": "integer", "description": "Maximum matches to inspect."},
        },
        ["title", "name"],
    )
    add_auto(
        "pc_screen_understand",
        "Describe a window using UI Automation geometry, with optional local OCR.",
        False,
        {
            "title": {**str_prop, "description": "Part of the window title."},
            "depth": {"type": "integer", "description": "Tree depth, 1-6."},
            "limit": {"type": "integer", "description": "Maximum controls to return."},
            "ocr": {"type": "boolean", "description": "Also read visible text with local OCR."},
        },
        [],
        timeout=150.0,
    )
    add_auto(
        "pc_screen_vision",
        "Capture a live screenshot and analyze UI elements, labels, fields, buttons, and coordinates using a vision model (falls back to UIA + OCR if offline).",
        False,
        {
            "question": {**str_prop, "description": "What to inspect or locate on the screen."},
            "title": {**str_prop, "description": "Optional target window title for UIA/OCR fallback."},
        },
        [],
        timeout=60.0,
    )
    add_auto(
        "pc_media_understand",
        "Analyze a supported audio (.mp3, .wav, .ogg, .m4a, .aac, .flac) or video (.mp4, .webm, .mov) file up to 15 MB via Gemini multimodal input.",
        False,
        {
            "path": {**str_prop, "description": "Absolute path to the audio or video file."},
            "question": {**str_prop, "description": "Question or summary request for the media."},
        },
        ["path"],
        timeout=60.0,
    )
    add_auto(
        "pc_ocr_status",
        "Report whether local OCR is available on this machine.",
        False,
        {},
        [],
    )
    add_auto(
        "pc_win_click",
        "Click a named control inside a window.",
        True,
        {
            "title": {**str_prop, "description": "Part of the window title."},
            "name": {**str_prop, "description": "Control name or label to click."},
            "kind": {**str_prop, "description": "Optional control type filter, e.g. Button."},
        },
        ["title", "name"],
    )
    add_auto(
        "pc_win_type",
        "Type text into a window, optionally into a named control.",
        True,
        {
            "title": {**str_prop, "description": "Part of the window title."},
            "text": {**str_prop, "description": "Text to type."},
            "name": {**str_prop, "description": "Optional control to focus first."},
        },
        ["title", "text"],
    )
    add_auto(
        "pc_win_keys",
        "Send keyboard keys to a window, e.g. {Enter} or ^s. Defaults to the active window.",
        True,
        {
            "title": {**str_prop, "description": "Part of the window title; omit for the active window."},
            "keys": {**str_prop, "description": "Key sequence to send."},
        },
        ["keys"],
    )
    add_auto(
        "pc_win_read",
        "Read visible text from a window.",
        False,
        {
            "title": {**str_prop, "description": "Part of the window title."},
            "limit": {"type": "integer", "description": "Maximum text nodes."},
        },
        ["title"],
    )
    add_auto(
        "pc_win_wait",
        "Wait until a window, or a named control inside it, appears.",
        False,
        {
            "title": {**str_prop, "description": "Part of the window title."},
            "name": {**str_prop, "description": "Optional control name to wait for."},
            "timeout": {"type": "number", "description": "Seconds to wait."},
        },
        ["title"],
    )
    add_auto(
        "pc_explorer",
        "Open a Windows folder such as Downloads, Documents or Desktop, or an absolute path.",
        False,
        {"args": {"type": "array", "items": {"type": "string"}, "description": "['open', 'downloads']"}},
        ["args"],
    )
    add_auto("pc_os_version", "Report the Windows version and build.", False)
    add_auto(
        "pc_open_first",
        "Open an installed desktop app by name, falling back to its website when it is not installed.",
        False,
        {
            "name": {**str_prop, "description": "Application or site name, for example youtube."},
            "url": {**str_prop, "description": "Website to open when the app is not installed."},
            "browser": {**str_prop, "description": "Browser to use: chrome, edge or brave."},
        },
        ["name"],
        timeout=60.0,
    )
    add_auto(
        "pc_settings",
        "Open a Windows Settings page: home, system, display, sound, bluetooth, network, personalization, update, power, about or apps.",
        False,
        {"page": {**str_prop, "description": "Settings page key."}},
        ["page"],
    )
    add_auto(
        "pc_system",
        "Control system state: volume, volume_set, mute, unmute, brightness, brightness_set, wifi, bluetooth, taskmgr, lock, sleep, restart, shutdown, shutdown_cancel, battery, status.",
        True,
        {
            "action": {**str_prop, "description": "Action to run."},
            "level": {"type": "number", "description": "0-100 for volume_set and brightness_set."},
            "state": {**str_prop, "description": "on or off for wifi and bluetooth."},
        },
        ["action"],
    )
    add_auto(
        "pc_youtube_play",
        "Search YouTube for a title and start playing the first matching result.",
        False,
        {
            "query": {**str_prop, "description": "Song or video title to play, or a condensed mood query like 'mind relaxing songs'."},
            "browser": {
                **str_prop,
                "description": "Browser to use: chrome, edge or brave. Omit for the default browser.",
            },
            "delegate": {"type": "boolean", "description": "True when the user left the exact pick to Kyara ('apne man se' / 'your choice'): play the top-ranked match instead of asking."},
        },
        ["query"],
        timeout=75.0,
    )
    add_auto(
        "pc_youtube_media",
        "Control the active YouTube player: state, skip_ad, forward, back, pause, resume, mute, unmute, volume.",
        False,
        {
            "action": {
                **str_prop,
                "description": "state, skip_ad, forward, back, pause, resume, mute, unmute or volume.",
            },
            "value": {
                "type": "number",
                "description": "Seconds for forward/back, or percent for volume.",
            },
            "browser": {
                **str_prop,
                "description": "Browser whose managed session to control: chrome, edge or brave.",
            },
        },
        ["action"],
        timeout=45.0,
    )
    add_auto(
        "pc_browser",
        "Control browser tabs and navigation: status, tabs, read, navigate, new_tab, switch, close, back, forward, refresh, search.",
        False,
        {
            "action": {
                **str_prop,
                "description": "status, tabs, read, navigate, new_tab, switch, close, back, forward, refresh or search.",
            },
            "browser": {
                **str_prop,
                "description": "Browser to control: chrome, edge or brave.",
            },
            "target": {
                **str_prop,
                "description": "URL, tab index or title, or search query, depending on the action.",
            },
            "engine": {
                **str_prop,
                "description": "Search engine for the search action: google, bing, duckduckgo or youtube.",
            },
        },
        ["action"],
        timeout=45.0,
    )
    add_auto(
        "pc_youtube_search",
        "Search YouTube and show the results page without starting playback.",
        False,
        {"query": {**str_prop, "description": "Search terms to look up."}},
        ["query"],
        timeout=45.0,
    )
    add_auto(
        "pc_scroll",
        "Scroll a window in small controlled steps so the user can inspect content.",
        False,
        {
            "title": {**str_prop, "description": "Window title fragment to scroll."},
            "direction": {**str_prop, "description": "down or up."},
            "steps": {"type": "integer", "description": "Number of screen steps."},
            "delay": {"type": "number", "description": "Seconds to pause between steps."},
        },
        ["title"],
    )
    add_auto(
        "pc_whatsapp_search",
        "Search WhatsApp by name and list the visible matching contacts or groups. Read-only: it never types or sends a message. Use it when asked to 'search <name> in WhatsApp' or when unsure which chat exists. With open_chat=true, open the single matching chat instead (asks which one when several different chats match); the currently open chat is closed first either way.",
        False,
        {
            "query": {**str_prop, "description": "Contact or group name to search for."},
            "open_chat": {"type": "boolean", "description": "Open the matching chat instead of only listing results. Default false."},
            "timeout": {"type": "number", "description": "Seconds to wait for WhatsApp."},
        },
        ["query"],
    )
    add_auto(
        "pc_whatsapp_compose",
        "Search WhatsApp for the contact by name, open the matching chat (asks which one when several different chats match; the active chat is closed first), verify the chat header, then type a message and leave it unsent (draft). Never sends.",
        True,
        {
            "contact": {**str_prop, "description": "Contact or group name to search for and open."},
            "message": {**str_prop, "description": "Message text to type."},
            "send": {"type": "boolean", "description": "True also presses Enter to send."},
        },
        ["contact", "message"],
        timeout=240.0,
    )
    add_auto(
        "pc_gmail_login",
        "Sign in to Gmail in the managed Edge browser: opens the Google sign-in page, fills the stored kyara-gmail credential from Windows Credential Manager (values never shown or logged), clicks Next, and verifies the mailbox loads. Stops and asks for your participation on any Google security challenge (2FA, CAPTCHA, passkey) — never bypasses them. The signed-in session persists in the managed browser profile.",
        True,
        {
            "timeout": {"type": "number", "description": "Seconds to wait for the flow to finish (default 60)."},
        },
        required=[],
    )
    add_auto(
        "pc_whatsapp_send",
        "Search WhatsApp for the contact by name, open the matching chat (asks which one when several different chats match; never reuses the currently open chat), verify the chat header, then type the message and send it once. Sending needs approval.",
        True,
        {
            "contact": {**str_prop, "description": "Contact or group name to search for."},
            "message": {**str_prop, "description": "Message text to send."},
        },
        ["contact", "message"],
        timeout=240.0,
    )
    add_auto(
        "pc_whatsapp_menu",
        "Open a WhatsApp chat, click its three-dot menu, read the visible menu items and close the menu.",
        False,
        {
            "contact": {**str_prop, "description": "Contact name to open. Empty uses the current chat."},
        },
        [],
    )
    add_auto(
        "pc_whatsapp_save_contact",
        "Save a WhatsApp contact using exact phone number and contact name with UIA read-back verification before clicking Save. Never sends any message.",
        True,
        {
            "number": {**str_prop, "description": "Exact phone number provided by the user."},
            "name": {**str_prop, "description": "Exact contact name provided by the user."},
            "timeout": {"type": "number", "description": "Timeout in seconds (default 55)."},
        },
        ["number", "name"],
        timeout=90.0,
    )
    add_auto(
        "pc_task_run",
        "Run several desktop tasks with dependencies, concurrency and serialized input.",
        True,
        {
            "tasks": {
                "type": "array",
                "description": "Tasks with id, tool, arguments and optional depends_on.",
                "items": {"type": "object"},
            }
        },
        ["tasks"],
    )
    add_auto(
        "pc_mouse",
        "Move, click, double-click, right-click, scroll or drag the mouse.",
        True,
        {
            "action": {
                **str_prop,
                "description": "move, click, double_click, right_click, scroll or drag.",
            },
            "x": {"type": "integer", "description": "Screen x coordinate."},
            "y": {"type": "integer", "description": "Screen y coordinate."},
            "amount": {"type": "integer", "description": "Scroll steps; negative scrolls up."},
            "to_x": {"type": "integer", "description": "Drag destination x."},
            "to_y": {"type": "integer", "description": "Drag destination y."},
            "window": {
                **str_prop,
                "description": "Target window title fragment; when set the click is refused if the window moved, resized, closed or changed identity.",
            },
            "expect_hwnd": {
                "type": "integer",
                "description": "Expected window handle from an earlier locate; a mismatch aborts the click.",
            },
            "expect_rect": {
                "type": "object",
                "description": "Expected window rectangle from an earlier locate; drift beyond tolerance aborts the click.",
            },
            "tolerance": {
                "type": "integer",
                "description": "Allowed pixel drift before the target counts as stale (default 8).",
            },
        },
        ["action"],
    )
    add_auto(
        "pc_window",
        "Report the active window, check whether an app is running, switch apps, or minimize, maximize, restore and close a window.",
        True,
        {
            "action": {
                **str_prop,
                "description": "active, running, switch, minimize, maximize, restore or close.",
            },
            "title": {**str_prop, "description": "Window title fragment or application name."},
            "timeout": {"type": "number", "description": "Seconds to wait for the window."},
        },
        ["action"],
    )
    add_auto(
        "pc_click_ui",
        "Find a button or control by its visible/accessibile name on screen, move the cursor to it and click, double-click or right-click it.",
        True,
        {
            "description": {**str_prop, "description": "The visible text or accessible name of the control, e.g. 'search button'."},
            "action": {**str_prop, "description": "click (default), double or right."},
            "window": {**str_prop, "description": "Optional window title fragment to search inside."},
            "timeout": {"type": "number", "description": "Seconds to search for the element."},
        },
        ["description"],
    )
    add_auto(
        "pc_explorer_nav",
        "Navigate an open File Explorer window: open a path, select an item, or go back, forward and up.",
        False,
        {
            "action": {**str_prop, "description": "open, select, back, forward or up."},
            "target": {**str_prop, "description": "Path or item name."},
            "timeout": {"type": "number", "description": "Seconds to wait for Explorer."},
        },
        ["action"],
    )
    add_auto(
        "pc_learn",
        "List, add, update, disable or delete persistent correction rules learned from the user.",
        False,
        {
            "action": {
                **str_prop,
                "description": "list, active, add, update, enable, disable, delete or match.",
            },
            "rule_id": {**str_prop, "description": "Rule identifier, or a text hint to find it."},
            "mistake": {**str_prop, "description": "What went wrong."},
            "correct": {**str_prop, "description": "The behaviour to apply next time."},
            "trigger": {**str_prop, "description": "When the rule should apply."},
            "rule_action": {
                **str_prop,
                "description": "Tool the rule governs, for example pc_open_url.",
            },
        },
        ["action"],
    )
    add_auto(
        "pc_app_focus",
        "Bring a running application window to the foreground by title.",
        False,
        {
            "title": {**str_prop, "description": "Part of the window title."},
            "timeout": {"type": "number", "description": "Seconds to wait."},
        },
        ["title"],
    )
    add_auto(
        "pc_win_controls",
        "Inspect the accessible controls of any window: buttons, fields, menus, lists.",
        False,
        {
            "title": {**str_prop, "description": "Part of the window title."},
            "depth": {"type": "integer", "description": "Tree depth to walk."},
            "limit": {"type": "integer", "description": "Maximum controls to return."},
            "timeout": {"type": "number", "description": "Seconds to wait."},
        },
        ["title"],
    )
    add_auto(
        "pc_task_run",
        "Run an ordered multi-application plan. Independent tasks run concurrently, "
        "dependent ones in order, and input actions are serialized.",
        False,
        {
            "tasks": {
                "type": "array",
                "description": "Ordered tasks: [{tool, arguments, depends_on}].",
                "items": {
                    "type": "object",
                    "properties": {
                        "tool": {"type": "string"},
                        "arguments": {"type": "object"},
                        "depends_on": {"type": "array", "items": {"type": "integer"}},
                    },
                    "required": ["tool"],
                    "additionalProperties": False,
                },
            }
        },
        ["tasks"],
    )
    add_auto(
        "pc_api_list",
        "List API Hub providers with enabled state, commercial status, caps, cache TTL and remaining quota.",
        False,
        {},
        [],
    )
    add_auto(
        "pc_api_call",
        "Call one allowlisted API Hub endpoint by provider and endpoint id. Never accepts a URL.",
        False,
        {
            "provider": {**str_prop, "description": "Provider id from pc_api_list, e.g. frankfurter."},
            "endpoint": {**str_prop, "description": "Endpoint id from pc_api_list, e.g. latest."},
            "params": {"type": "object", "description": "Typed parameters declared for that endpoint."},
        },
        ["provider", "endpoint"],
    )
    for _fname, _fdesc, _fside, _fprops, _freq in pc_files.FILE_TOOLS:
        add_auto(_fname, _fdesc, _fside, _fprops or None, _freq or None)
    for _fname, _fdesc, _fside, _fprops, _freq in credman.CREDS_TOOLS:
        add_auto(_fname, _fdesc, _fside, _fprops or None, _freq or None)
    return specs


REGISTRY: dict[str, ToolSpec] = _build()


def specs() -> list[dict[str, Any]]:
    return [spec.schema() for spec in REGISTRY.values()]


def names() -> list[str]:
    return sorted(REGISTRY)


def get(name: str) -> ToolSpec | None:
    return REGISTRY.get(name)


def _validate(spec: ToolSpec, arguments: dict[str, Any]) -> str:
    schema = spec.parameters
    properties = schema.get("properties") or {}
    for key in schema.get("required") or []:
        if key not in arguments:
            return f"missing required argument {key!r}"
    if schema.get("additionalProperties") is False:
        for key in arguments:
            if key not in properties:
                return f"unexpected argument {key!r}"
    for key, value in arguments.items():
        rule = properties.get(key) or {}
        expected = rule.get("type")
        if expected == "array" and not isinstance(value, list):
            return f"argument {key!r} must be an array"
        if expected == "string" and not isinstance(value, str):
            return f"argument {key!r} must be a string"
        if expected == "array":
            items = (rule.get("items") or {}).get("type")
            if items == "string" and any(not isinstance(item, str) for item in value):
                return f"argument {key!r} must contain only strings"
    return ""


def parse_arguments(raw: Any) -> tuple[dict[str, Any], str]:
    if isinstance(raw, dict):
        return raw, ""
    if raw is None or raw == "":
        return {}, ""
    if not isinstance(raw, str):
        return {}, "arguments must be a JSON object"
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        return {}, f"invalid JSON arguments: {exc.msg}"
    if not isinstance(parsed, dict):
        return {}, "arguments must be a JSON object"
    return parsed, ""


async def execute(name: str, arguments: dict[str, Any], request_id: str | None = None) -> ToolResult:
    spec = REGISTRY.get(name)
    if spec is None:
        return ToolResult("", name, False, json.dumps({"ok": False, "error": f"unknown tool {name!r}"}), "unknown tool")
    problem = _validate(spec, arguments)
    if problem:
        return ToolResult("", name, False, json.dumps({"ok": False, "error": problem}), problem)
    rule = learning.resolve(name, arguments)
    if rule.get("conflict"):
        message = str(rule.get("message") or "saved rules conflict")
        return ToolResult(
            "",
            name,
            False,
            json.dumps({"ok": False, "error": message, "conflict": True}),
            message,
        )
    arguments = rule.get("arguments") or arguments
    applied_rules = [str(r.get("id") or "") for r in (rule.get("applied") or [])]
    category = (
        policy.classify(name, arguments=arguments)
        if name in policy._ARG_SENSITIVE or name in ("pc_system", "pc_whatsapp_compose")
        else spec.category
    )
    if policy.requires_approval(category) and not policy.auto_send_allowed(name) and not policy.auto_save_contact_allowed(name):
        if not settings.tools_allow_side_effects:
            message = f"{name} is {category} and side effects are disabled; it was not executed"
            return ToolResult("", name, False, json.dumps({"ok": False, "error": message}), message)
        if not settings.tools_auto_approve:
            token = await approval_broker.request(
                name, arguments, f"{spec.description} ({policy.describe(category)})"
            )
            approved = await approval_broker.wait(token)
            if not approved:
                message = f"{name} was not approved; the action was cancelled"
                return ToolResult(
                    "",
                    name,
                    False,
                    json.dumps({"ok": False, "error": message, "approval": "denied_or_timeout"}),
                    message,
                )
    def _summarise(out: Any) -> str:
        text = ""
        if isinstance(out, dict):
            text = str(out.get("message") or out.get("error") or "")
        else:
            text = str(out)[:160]
        if applied_rules:
            text = f"{text} [rules: {','.join(applied_rules)}]"
        return text

    outcome, record = await execution.run(
        name,
        lambda: asyncio.to_thread(spec.handler, arguments),
        request_id=request_id,
        timeout=spec.timeout,
        side_effecting=policy.requires_approval(category),
        lock_key=f"tool:{name}" if policy.requires_approval(category) else None,
        summarise=_summarise,
    )
    try:
        import permissions as _permissions

        _permissions.audit(
            name,
            _permissions.decide(name, arguments),
            record.status.value,
            record.request_id,
        )
    except Exception:
        pass
    if record.status is execution.Status.UNCERTAIN:
        message = record.error or f"{name} did not complete"
        return ToolResult(
            "",
            name,
            False,
            json.dumps({"ok": False, "error": message, "status": "uncertain"}),
            message,
            status=record.status.value,
            duration_ms=record.duration_ms,
            request_id=record.request_id,
        )
    if record.status is execution.Status.FAILED and outcome is None:
        # Never started (e.g. queued too long behind the same tool's lock):
        # report the real reason as a plain failure, not a success.
        message = record.error or f"{name} failed"
        return ToolResult(
            "",
            name,
            False,
            json.dumps({"ok": False, "error": message, "status": "failed"}),
            message,
            status=record.status.value,
            duration_ms=record.duration_ms,
            request_id=record.request_id,
        )
    ok = bool(outcome.get("ok")) if isinstance(outcome, dict) else bool(record.status is execution.Status.COMPLETED)
    if applied_rules and isinstance(outcome, dict):
        outcome = {**outcome, "rules_applied": applied_rules}
    return ToolResult(
        "",
        name,
        ok,
        json.dumps(outcome, ensure_ascii=False, default=str),
        status=record.status.value,
        verified=record.verification,
        duration_ms=record.duration_ms,
        request_id=record.request_id,
    )


@dataclass
class ExecutionState:
    """Per-logical-request tool execution ledger.

    Guarantees a side-effecting tool runs at most once per request even when a
    provider fails mid-cycle and the next model replays the same tool call.
    """

    results: dict[str, ToolResult] = field(default_factory=dict)
    executed: set[str] = field(default_factory=set)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def key(self, call_id: str, name: str, arguments: dict[str, Any]) -> str:
        if call_id:
            return call_id
        return f"{name}:{json.dumps(arguments, sort_keys=True, default=str)}"

    async def run(self, call_id: str, name: str, arguments: dict[str, Any]) -> ToolResult:
        key = self.key(call_id, name, arguments)
        async with self._lock:
            cached = self.results.get(key)
            if cached is not None:
                return cached
            if key in self.executed:
                return ToolResult(call_id, name, False, json.dumps({"ok": False, "error": "already executed"}), "already executed")
            self.executed.add(key)
        result = await execute(name, arguments)
        result.call_id = call_id or key
        async with self._lock:
            self.results[key] = result
        return result
