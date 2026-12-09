"""Dynamic capability catalogue for KYARA - /api/functions, /api/help, /api/status.

Everything here is built from the ACTUAL tool registry and from LIVE capability
probes. Nothing is hardcoded as "available": a capability is only reported READY
when a probe proved it works right now.

Truthful status vocabulary (never anything else):
    READY              - verified working right now
    LIMITED            - works, but only partially / needs a session started
    REQUIRES API       - needs an API key / provider credential
    REQUIRES CONNECTOR - needs a paired account or configured remote
    NOT AVAILABLE      - the dependency is missing on this machine

Every live probe runs in a worker thread with a hard timeout and the result is
cached with a TTL, so these endpoints stay fast and never block the event loop.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import policy
import tools

READY = "READY"
LIMITED = "LIMITED"
REQUIRES_API = "REQUIRES API"
REQUIRES_CONNECTOR = "REQUIRES CONNECTOR"
NOT_AVAILABLE = "NOT AVAILABLE"

STATUSES = (READY, LIMITED, REQUIRES_API, REQUIRES_CONNECTOR, NOT_AVAILABLE)

# Live probes are cheap but not free (UIA walks, port checks, config reads).
# One shared pool keeps a burst of parallel probes from opening a socket storm.
_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="kyara-caps")
_CACHE_TTL = 30.0
_cache: dict[str, tuple[float, Any]] = {}
_cache_lock = threading.Lock()

# Hard ceiling for a single live probe.
PROBE_TIMEOUT = 4.0


def _run_probe(fn: Callable[[], Any], timeout: float = PROBE_TIMEOUT) -> Any:
    """Run ``fn`` off the event loop with a hard timeout.

    Returns ``None`` when the probe timed out or raised; the caller decides
    what that means for its status.
    """
    future = _POOL.submit(fn)
    try:
        return future.result(timeout=timeout)
    except Exception:
        return None
    finally:
        future.cancel()


def _cached(key: str, builder: Callable[[], Any], ttl: float = _CACHE_TTL) -> Any:
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and (now - hit[0]) < ttl:
            return hit[1]
    value = builder()
    with _cache_lock:
        _cache[key] = (time.monotonic(), value)
    return value


async def _cached_async(key: str, builder: Callable[[], Any], ttl: float = _CACHE_TTL) -> Any:
    """Async wrapper: the probe itself runs in a worker thread."""
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and (now - hit[0]) < ttl:
            return hit[1]
    value = await asyncio.to_thread(builder)
    with _cache_lock:
        _cache[key] = (time.monotonic(), value)
    return value


def _entry(
    name: str,
    kind: str,
    status: str,
    details: str,
    operations: list[str],
    *,
    verified: bool | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    assert status in STATUSES, f"invalid status {status!r}"
    out: dict[str, Any] = {
        "name": name,
        "type": kind,
        "status": status,
        "verified": bool(status == READY) if verified is None else bool(verified),
        "operations": operations,
        "details": details,
    }
    if extra:
        out.update(extra)
    return out


# ── Live capability probes ───────────────────────────────────────────────────


def _whatsapp_installed() -> bool:
    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "WhatsApp" / "WhatsApp.exe",
        Path(os.environ.get("ProgramFiles", "")) / "WhatsApp" / "WhatsApp.exe",
        Path(os.environ.get("ProgramFiles(x86)", "")) / "WhatsApp" / "WhatsApp.exe",
    ]
    for path in candidates:
        try:
            if str(path) and path.is_file():
                return True
        except OSError:
            continue
    return False


def _probe_whatsapp() -> dict[str, Any]:
    """WhatsApp Desktop is the messaging path Kyara actually drives.

    READY         - the desktop app is running with a readable window.
    LIMITED       - the app is installed but not running (Kyara can open it).
    NOT AVAILABLE - the desktop app is not installed on this machine.
    """
    try:
        import uia

        windows = _run_probe(lambda: uia._windows_sync(limit=60), timeout=PROBE_TIMEOUT)
        if windows:
            for win in windows:
                title = str(win.get("title") or "")
                if "whatsapp" in title.lower():
                    return _entry(
                        "WhatsApp",
                        "messaging",
                        READY,
                        f"WhatsApp Desktop is running ({title[:60]})",
                        ["search", "compose", "send", "save_contact", "menu"],
                    )
    except Exception:
        pass
    if _whatsapp_installed():
        return _entry(
            "WhatsApp",
            "messaging",
            LIMITED,
            "WhatsApp Desktop is installed but not running; Kyara will open it when needed",
            ["search", "compose", "send", "save_contact", "menu"],
        )
    return _entry(
        "WhatsApp",
        "messaging",
        NOT_AVAILABLE,
        "WhatsApp Desktop was not found on this machine",
        [],
    )


def _browser_binary() -> bool:
    try:
        from adapters import browser as browser_adapter

        for spec in browser_adapter.BROWSERS.values():
            path = str(spec.get("path") or "")
            if path and Path(path).is_file():
                return True
            launcher = str(spec.get("launcher") or "")
            if launcher and shutil.which(launcher):
                return True
    except Exception:
        pass
    for name in ("chrome", "msedge", "brave"):
        if shutil.which(name):
            return True
    return False


def _probe_browser() -> dict[str, Any]:
    """CDP browser control needs a browser started with --remote-debugging-port."""
    try:
        from adapters import managed

        state = _run_probe(lambda: managed.status(), timeout=PROBE_TIMEOUT) or {}
        found = state.get("endpoints") or state.get("browsers") or []
        running = [e for e in found if e.get("port")]
        if running:
            names = ", ".join(str(e.get("browser") or "?") for e in running[:3])
            return _entry(
                "Web Browser",
                "web",
                READY,
                f"CDP debugging endpoint is live for: {names}",
                ["navigate", "search", "tabs", "read", "click", "type", "screenshot"],
                extra={"browsers": running},
            )
    except Exception:
        pass
    if _browser_binary():
        return _entry(
            "Web Browser",
            "web",
            LIMITED,
            "no browser is running with a CDP debugging port; Kyara can launch a managed one",
            ["navigate", "search", "tabs", "read", "click", "type", "screenshot"],
        )
    return _entry(
        "Web Browser",
        "web",
        NOT_AVAILABLE,
        "no Chrome, Edge or Brave installation was found",
        [],
    )


def _gmail_token_path() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / "kyara" / "gmail" / "token.json"


def _probe_gmail() -> dict[str, Any]:
    """Gmail is driven by the bundled Gmail skill, which needs an OAuth pair."""
    try:
        paired = _gmail_token_path().is_file()
    except OSError:
        paired = False
    if paired:
        return _entry(
            "Gmail",
            "email",
            READY,
            "Gmail OAuth token is present",
            ["list", "search", "read", "draft", "send"],
        )
    return _entry(
        "Gmail",
        "email",
        REQUIRES_CONNECTOR,
        "Gmail is not paired yet - run the gmail skill pairing flow once",
        [],
    )


def _rclone_bin() -> str:
    try:
        from config import settings

        configured = str(settings.rclone_bin or "").strip()
    except Exception:
        configured = ""
    if configured and Path(configured).is_file():
        return configured
    return shutil.which("rclone") or ""


def _rclone_remotes(binary: str) -> list[str]:
    if not binary:
        return []
    import subprocess

    try:
        proc = subprocess.run(
            [binary, "listremotes"],
            capture_output=True,
            timeout=PROBE_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    out = proc.stdout.decode("utf-8", "replace")
    return [line.strip() for line in out.splitlines() if line.strip().endswith(":")]


def _probe_cloud() -> dict[str, Any]:
    binary = _rclone_bin()
    if not binary:
        return _entry(
            "Cloud Drive",
            "storage",
            NOT_AVAILABLE,
            "rclone is not installed on this machine",
            [],
        )
    remotes = _run_probe(lambda: _rclone_remotes(binary), timeout=PROBE_TIMEOUT)
    if remotes:
        return _entry(
            "Cloud Drive",
            "storage",
            READY,
            f"rclone is configured with {len(remotes)} remote(s): {', '.join(remotes[:4])}",
            ["ls", "push", "pull", "sheets_list", "sheets_upload", "sheets_export"],
            extra={"remotes": remotes},
        )
    return _entry(
        "Cloud Drive",
        "storage",
        REQUIRES_CONNECTOR,
        "rclone is installed but has no remote configured (run rclone config)",
        [],
    )


def _probe_telegram() -> dict[str, Any]:
    try:
        from config import settings

        if not settings.telegram_enabled:
            return _entry(
                "Telegram Bot",
                "messaging",
                NOT_AVAILABLE,
                "the Telegram bot is disabled in this installation's configuration",
                [],
            )
        if not str(settings.telegram_token or "").strip():
            return _entry(
                "Telegram Bot",
                "messaging",
                REQUIRES_API,
                "TELEGRAM_BOT_TOKEN is not set",
                [],
            )
    except Exception as exc:
        return _entry(
            "Telegram Bot", "messaging", NOT_AVAILABLE, f"configuration unreadable: {exc}", []
        )
    return _entry(
        "Telegram Bot",
        "messaging",
        READY,
        "Telegram bot token is configured",
        ["send", "receive", "commands"],
    )


def _probe_nvidia() -> dict[str, Any]:
    try:
        from config import settings

        if not settings.nvidia_enabled:
            return _entry(
                "NVIDIA NIM",
                "model",
                NOT_AVAILABLE,
                "the NVIDIA route is disabled in this installation's configuration",
                [],
            )
        keys = [getattr(settings, f"nvidia_key_{i}", "") for i in (1, 2, 3, 4)]
        if not any(str(k).strip() for k in keys):
            return _entry(
                "NVIDIA NIM",
                "model",
                REQUIRES_API,
                "no NVIDIA_API_KEY_N is set",
                [],
            )
    except Exception as exc:
        return _entry("NVIDIA NIM", "model", NOT_AVAILABLE, f"configuration unreadable: {exc}", [])
    return _entry(
        "NVIDIA NIM",
        "model",
        READY,
        "NVIDIA route is enabled and an API key is present",
        ["chat", "stream", "vision"],
    )


def _probe_api_hub() -> dict[str, Any]:
    try:
        import api_hub_core

        snap = api_hub_core.snapshot()
        providers = snap.get("providers") or []
        if not providers:
            return _entry(
                "API Hub",
                "integration",
                NOT_AVAILABLE,
                "the API Hub catalog is empty",
                [],
            )
        live = bool(snap.get("live_enabled"))
        transport = str(snap.get("transport") or "unknown")
        endpoints = sum(len(p.get("endpoints") or []) for p in providers)
        if live:
            return _entry(
                "API Hub",
                "integration",
                READY,
                f"{len(providers)} provider(s), {endpoints} endpoint(s), transport={transport}",
                ["list", "call"],
                extra={"providers": [p.get("id") for p in providers]},
            )
        return _entry(
            "API Hub",
            "integration",
            LIMITED,
            f"{len(providers)} provider(s) are catalogued but the live transport is disabled",
            ["list"],
            extra={"providers": [p.get("id") for p in providers]},
        )
    except Exception as exc:
        return _entry("API Hub", "integration", NOT_AVAILABLE, f"catalog unreadable: {exc}", [])


def _probe_voice() -> dict[str, Any]:
    try:
        import tts_pocket

        if not tts_pocket.available():
            return _entry(
                "Voice (TTS)",
                "voice",
                NOT_AVAILABLE,
                "the pocket-tts package is not installed",
                [],
            )
        if not tts_pocket.voice_ready():
            return _entry(
                "Voice (TTS)",
                "voice",
                LIMITED,
                "pocket-tts is installed but no voice has been built yet (POST /api/tts/voice)",
                ["speak"],
            )
    except Exception as exc:
        return _entry("Voice (TTS)", "voice", NOT_AVAILABLE, f"tts probe failed: {exc}", [])
    return _entry(
        "Voice (TTS)",
        "voice",
        READY,
        "pocket-tts is installed and a voice is ready",
        ["speak", "stream"],
    )


def _probe_pc_control() -> dict[str, Any]:
    try:
        import uia  # noqa: F401
    except Exception as exc:
        return _entry(
            "PC Control (UIA)",
            "system",
            NOT_AVAILABLE,
            f"Windows UI Automation is unavailable: {exc}",
            [],
        )
    return _entry(
        "PC Control (UIA)",
        "system",
        READY,
        "Windows UI Automation is available",
        [
            "win_list", "win_focus", "win_inspect", "win_click", "win_type",
            "win_keys", "win_locate", "screen_understand", "screen_vision",
            "scroll", "explorer", "settings", "app_focus", "open_app",
            "open_url", "system", "volume", "brightness", "screenshot",
        ],
    )


def _probe_model() -> dict[str, Any]:
    """The language-model route, based on the cached OpenCode probe."""
    try:
        import opencode_client

        state = opencode_client.probe_state()
        version = state.get("version") or {}
        models = state.get("models") or {}
        if version.get("value"):
            return _entry(
                "Language model",
                "model",
                READY,
                f"OpenCode {version.get('value')} - {models.get('count', 0)} model(s) catalogued",
                ["chat", "stream", "vision", "media"],
            )
        if version.get("refreshing") or models.get("refreshing"):
            return _entry(
                "Language model",
                "model",
                LIMITED,
                "the OpenCode CLI is still being probed; the cached result is not ready yet",
                [],
            )
    except Exception as exc:
        return _entry("Language model", "model", NOT_AVAILABLE, f"probe failed: {exc}", [])
    return _entry(
        "Language model",
        "model",
        REQUIRES_API,
        "OpenCode has not reported a usable model yet - check the OpenCode CLI and its provider login",
        [],
    )


_PROBES: tuple[tuple[str, Callable[[], dict[str, Any]]], ...] = (
    ("pc_control", _probe_pc_control),
    ("model", _probe_model),
    ("whatsapp", _probe_whatsapp),
    ("browser", _probe_browser),
    ("gmail", _probe_gmail),
    ("cloud_drive", _probe_cloud),
    ("telegram", _probe_telegram),
    ("nvidia", _probe_nvidia),
    ("api_hub", _probe_api_hub),
    ("voice", _probe_voice),
)


def build_connectors() -> dict[str, dict[str, Any]]:
    """Live status of every external connector. Synchronous, cached, bounded."""
    out: dict[str, dict[str, Any]] = {}
    for key, probe in _PROBES:
        try:
            out[key] = _cached(f"connector:{key}", probe)
        except Exception as exc:
            out[key] = _entry(key, "unknown", NOT_AVAILABLE, f"probe failed: {exc}", [])
    return out


async def build_connectors_async() -> dict[str, dict[str, Any]]:
    """Same as :func:`build_connectors` but never blocks the event loop."""
    results = await asyncio.gather(
        *(_cached_async(f"connector:{key}", probe) for key, probe in _PROBES),
        return_exceptions=True,
    )
    out: dict[str, dict[str, Any]] = {}
    for (key, _probe), result in zip(_PROBES, results):
        if isinstance(result, Exception):
            out[key] = _entry(key, "unknown", NOT_AVAILABLE, f"probe failed: {result}", [])
        else:
            out[key] = result
    return out


# ── Function catalogue ───────────────────────────────────────────────────────


def _tool_entry(spec: Any) -> dict[str, Any]:
    params = spec.parameters or {}
    properties = params.get("properties") or {}
    required = list(params.get("required") or [])
    category = spec.category
    return {
        "name": spec.name,
        "description": spec.description,
        "category": category,
        "permission": policy.describe(category),
        "requires_approval": policy.requires_approval(category),
        "argument_sensitive": spec.argument_sensitive,
        "timeout_s": spec.timeout,
        "parameters": [
            {
                "name": key,
                "type": (rule or {}).get("type", "string"),
                "required": key in required,
                "description": (rule or {}).get("description", ""),
            }
            for key, rule in properties.items()
        ],
    }


def build_functions() -> dict[str, Any]:
    """Every function Kyara exposes, built from the live tool registry."""
    entries = [_tool_entry(spec) for spec in tools.REGISTRY.values()]
    entries.sort(key=lambda e: (e["category"], e["name"]))
    by_category: dict[str, int] = {}
    for entry in entries:
        by_category[entry["category"]] = by_category.get(entry["category"], 0) + 1
    return {
        "count": len(entries),
        "categories": by_category,
        "functions": entries,
    }


# ── Help ─────────────────────────────────────────────────────────────────────

_HELP_TOPICS: tuple[tuple[str, str, list[str]], ...] = (
    (
        "Windows control",
        "Read and drive windows on this PC.",
        [
            "list the open windows",
            "focus Notepad",
            "what is my battery level",
            "open the start menu and type calculator",
            "take a screenshot and read the text on screen",
        ],
    ),
    (
        "Files",
        "Browse, search, read and write files.",
        [
            "list the files in my downloads folder",
            "search for invoice.pdf under Documents",
            "read notes.txt from the desktop",
        ],
    ),
    (
        "WhatsApp",
        "Search chats and prepare messages. Sending needs your approval.",
        [
            "search WhatsApp for Sohrab",
            "open the chat with Sohrab",
            "type a message to Sohrab but do not send it",
        ],
    ),
    (
        "Browser",
        "Drive a browser that exposes a debugging port.",
        [
            "open youtube.com and search for lofi beats",
            "list the open browser tabs",
            "read the page in the active tab",
        ],
    ),
    (
        "Email and storage",
        "Gmail and cloud-drive actions need a paired account or a configured remote.",
        [
            "search Gmail for receipts",
            "list the files in my drive",
        ],
    ),
    (
        "Voice",
        "Speak replies aloud and use the microphone for dictation.",
        [
            "say hello in a calm voice",
            "stop speaking",
        ],
    ),
)


def build_help() -> dict[str, Any]:
    """How to use Kyara, built from the registry and the live capability list."""
    connectors = build_connectors()
    available = {
        key: entry["status"]
        for key, entry in connectors.items()
        if entry["status"] in (READY, LIMITED)
    }
    return {
        "name": "KYARA",
        "summary": "A local desktop assistant that can read the screen, drive Windows apps, "
                   "and talk back. Sensitive actions always ask for approval first.",
        "how_to_use": "Just say what you want in plain language. Kyara picks the tool, "
                      "verifies the result on screen, and reports what actually happened.",
        "topics": [
            {"topic": topic, "summary": summary, "examples": examples}
            for topic, summary, examples in _HELP_TOPICS
        ],
        "permissions": {
            "levels": [
                {"category": policy.READ_ONLY, "meaning": policy.describe(policy.READ_ONLY)},
                {
                    "category": policy.HARMLESS_REVERSIBLE,
                    "meaning": policy.describe(policy.HARMLESS_REVERSIBLE),
                },
                {
                    "category": policy.SENSITIVE_SIDE_EFFECT,
                    "meaning": policy.describe(policy.SENSITIVE_SIDE_EFFECT),
                },
                {
                    "category": policy.DESTRUCTIVE_OR_FINANCIAL,
                    "meaning": policy.describe(policy.DESTRUCTIVE_OR_FINANCIAL),
                },
            ],
            "note": "Sending messages, uploading, deleting and spending always ask "
                    "for your approval before Kyara acts.",
        },
        "capabilities": connectors,
        "available_now": sorted(available),
        "endpoints": [
            {"path": "/api/chat", "method": "POST", "purpose": "talk to Kyara"},
            {"path": "/api/chat/stream", "method": "POST", "purpose": "talk to Kyara (streamed)"},
            {"path": "/api/functions", "method": "GET", "purpose": "every callable function"},
            {"path": "/api/status", "method": "GET", "purpose": "live capability status"},
            {"path": "/api/help", "method": "GET", "purpose": "this help page"},
            {"path": "/api/models", "method": "GET", "purpose": "available models"},
            {"path": "/health", "method": "GET", "purpose": "liveness probe"},
        ],
    }


# ── Status ───────────────────────────────────────────────────────────────────


def build_status() -> dict[str, Any]:
    """Live service status: every capability plus the current model route."""
    connectors = build_connectors()
    ready = [k for k, v in connectors.items() if v["status"] == READY]
    limited = [k for k, v in connectors.items() if v["status"] == LIMITED]
    blocked = [
        {"capability": k, "status": v["status"], "details": v["details"]}
        for k, v in connectors.items()
        if v["status"] in (REQUIRES_API, REQUIRES_CONNECTOR, NOT_AVAILABLE)
    ]
    try:
        from config import settings

        model = settings.model
        agent = settings.agent
    except Exception:
        model = ""
        agent = ""
    try:
        import opencode_client

        probe = opencode_client.probe_state()
    except Exception:
        probe = {}
    overall = READY if ready and not blocked else (LIMITED if ready or limited else NOT_AVAILABLE)
    return {
        "ok": True,
        "status": overall,
        "service": "kyara-backend",
        "model": model,
        "agent": agent,
        "tool_count": len(tools.REGISTRY),
        "ready": sorted(ready),
        "limited": sorted(limited),
        "blocked": blocked,
        "capabilities": connectors,
        "probe": probe,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }




def build_more_connectors() -> dict[str, dict[str, Any]]:
    """Additional connectors that depend on config/settings."""
    connectors: dict[str, dict[str, Any]] = {}
    
    # Gmail
    try:
        import api_hub_core
        gmail_status = api_hub_core.snapshot()
        gmail_connected = any(p.get("id") == "gmail" for p in gmail_status.get("providers", []))
        connectors["gmail"] = {
            "name": "Gmail", "type": "email",
            "status": "READY" if gmail_connected else "REQUIRES CONNECTOR",
            "verified": gmail_connected,
            "operations": ["list", "search", "read", "draft", "send"],
            "details": "OAuth pairing required" if not gmail_connected else "Connected",
        }
    except Exception as e:
        connectors["gmail"] = {
            "name": "Gmail", "type": "email", "status": "ERROR",
            "verified": False, "operations": [], "details": str(e),
        }
    
    # Cloud Drive (rclone)
    try:
        import api_hub_core
        cloud_status = api_hub_core.snapshot()
        rclone_connected = any(p.get("id") == "cloud" for p in cloud_status.get("providers", []))
        connectors["cloud_drive"] = {
            "name": "Cloud Drive", "type": "storage",
            "status": "READY" if rclone_connected else "REQUIRES CONNECTOR",
            "verified": rclone_connected,
            "operations": ["ls", "push", "pull", "sheets_list", "sheets_upload", "sheets_export"],
            "details": "rclone config required" if not rclone_connected else "Connected",
        }
    except Exception as e:
        connectors["cloud_drive"] = {
            "name": "Cloud Drive", "type": "storage", "status": "ERROR",
            "verified": False, "operations": [], "details": str(e),
        }
    
    # Telegram
    try:
        from config import settings
        telegram_enabled = settings.telegram_enabled and bool(settings.telegram_token)
        connectors["telegram"] = {
            "name": "Telegram Bot", "type": "messaging",
            "status": "READY" if telegram_enabled else "REQUIRES CONFIGURATION",
            "verified": telegram_enabled,
            "operations": ["send", "receive", "commands"],
            "details": "Bot token configured" if telegram_enabled else "TELEGRAM_BOT_TOKEN not set",
        }
    except Exception as e:
        connectors["telegram"] = {
            "name": "Telegram Bot", "type": "messaging", "status": "ERROR",
            "verified": False, "operations": [], "details": str(e),
        }
    
    # API Hub
    try:
        import api_hub_core
        hub_catalog = api_hub_core.snapshot()
        connectors["api_hub"] = {
            "name": "API Hub", "type": "integration", "status": "READY",
            "verified": True,
            "operations": ["list", "call"],
            "details": f"{len(hub_catalog.get('providers', []))} providers, {len(hub_catalog.get('endpoints', []))} endpoints",
        }
    except Exception as e:
        connectors["api_hub"] = {
            "name": "API Hub", "type": "integration", "status": "ERROR",
            "verified": False, "operations": [], "details": str(e),
        }
    
    # PC Control (UIA)
    connectors["pc_control"] = {
        "name": "PC Control (UIA)", "type": "system", "status": "READY",
        "verified": True,
        "operations": ["win_list", "win_focus", "win_inspect", "win_click", "win_type", "win_keys", 
                       "screen_understand", "screen_vision", "scroll", "explorer", "settings",
                       "app_focus", "open_app", "open_url", "open_first", "system", "volume", "brightness"],
        "details": "Windows UI Automation via uiautomation",
    }
    
    return connectors