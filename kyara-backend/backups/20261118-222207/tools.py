from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from config import settings

PC_SCRIPT = settings.workdir / ".opencode" / "skills" / "pc-control" / "scripts" / "pc.py"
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
    side_effecting: bool = False
    timeout: float = TOOL_TIMEOUT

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

    def as_message(self) -> dict[str, Any]:
        return {"role": "tool", "tool_call_id": self.call_id, "content": self.content}


def _pc(verb: str, args: list[str]) -> dict[str, Any]:
    if not PC_SCRIPT.is_file():
        return {"ok": False, "error": f"pc-control script missing at {PC_SCRIPT}"}
    command = [sys.executable, str(PC_SCRIPT), verb, *args, "--json"]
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
    def handler(arguments: dict[str, Any]) -> Any:
        return _pc(verb, _str_list(arguments.get("args")))

    return handler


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
                "properties": properties or {},
                "required": required or [],
                "additionalProperties": False,
            },
            handler=_handle_pc(verb),
            side_effecting=verb in SIDE_EFFECT_VERBS,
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
        "Open a website in the default browser.",
        "web",
        {
            "args": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Verb arguments, e.g. ['open', 'https://example.com'].",
            }
        },
        ["args"],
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


async def execute(name: str, arguments: dict[str, Any]) -> ToolResult:
    spec = REGISTRY.get(name)
    if spec is None:
        return ToolResult("", name, False, json.dumps({"ok": False, "error": f"unknown tool {name!r}"}), "unknown tool")
    problem = _validate(spec, arguments)
    if problem:
        return ToolResult("", name, False, json.dumps({"ok": False, "error": problem}), problem)
    if spec.side_effecting and not settings.tools_allow_side_effects:
        message = f"{name} is side-effecting and requires approval; it was not executed"
        return ToolResult("", name, False, json.dumps({"ok": False, "error": message}), message)
    try:
        outcome = await asyncio.wait_for(asyncio.to_thread(spec.handler, arguments), timeout=spec.timeout)
    except asyncio.TimeoutError:
        message = f"{name} timed out after {spec.timeout}s"
        return ToolResult("", name, False, json.dumps({"ok": False, "error": message}), message)
    except Exception as exc:
        message = f"{name} raised {type(exc).__name__}"
        return ToolResult("", name, False, json.dumps({"ok": False, "error": message}), message)
    ok = bool(outcome.get("ok")) if isinstance(outcome, dict) else True
    return ToolResult("", name, ok, json.dumps(outcome, ensure_ascii=False, default=str))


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
