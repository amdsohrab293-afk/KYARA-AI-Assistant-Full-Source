from __future__ import annotations

import json
import re
from typing import Any

import fastpath

_SEQUENTIAL = re.compile(r"^\s*(?:,\s*)?(?:and\s+)?then\s*$", re.IGNORECASE)
_SPLIT = re.compile(
    r"(\s+and\s+then\s+|,\s*then\s+|\s+then\s+|\s+and\s+|,\s*|;\s*)",
    re.IGNORECASE,
)
_BLOCKED = re.compile(
    r"\b(?:send|delete|remove|upload|share|post|buy|pay|purchase|transfer|"
    r"verify|inspect|screen|vision|check|click|type|tell|explain|pc_[a-z_]+)\b",
    re.IGNORECASE,
)
_OPEN_TOOLS = {"pc_open_app", "pc_open_url", "pc_open_first", "pc_explorer"}
_ACTION_WORDS = re.compile(
    r"\b(?:play|pause|resume|next|previous|skip|search|chalao|chala|bajao|baja|sunao|volume|vol)\b",
    re.IGNORECASE,
)


def _clauses(text: str) -> list[tuple[str, bool]]:
    """Split into (clause, sequential_before) pairs."""
    raw = _SPLIT.split(text)
    out: list[tuple[str, bool]] = []
    sequential = False
    for index, chunk in enumerate(raw):
        if index % 2 == 1:
            sequential = bool(_SEQUENTIAL.match(chunk))
            continue
        clause = chunk.strip()
        if clause:
            out.append((clause, sequential))
            sequential = False
    return out


def plan(message: str) -> list[dict[str, Any]] | None:
    """Build a pc_task_run plan for a multi-app request, else None.

    Only harmless, unambiguous clauses qualify. Anything sensitive or unclear
    returns None so the model path keeps approval and clarification intact.
    """
    text = re.sub(r"\s+", " ", (message or "").strip())
    if not text or len(text) > 200:
        return None
    if _BLOCKED.search(text):
        return None
    youtube = fastpath._youtube_workflow(text)
    if youtube is not None and len(youtube) > 1:
        return [
            {"tool": intent.tool, "arguments": intent.arguments, "depends_on": []}
            for intent in youtube
        ]
    clauses = _clauses(text.lower())
    if len(clauses) < 2:
        return None
    tasks: list[dict[str, Any]] = []
    previous: int | None = None
    for clause, sequential in clauses:
        intent = fastpath._single(clause)
        if (
            intent is None
            and previous is not None
            and tasks[previous]["tool"] in _OPEN_TOOLS
            and not _ACTION_WORDS.search(clause)
        ):
            intent = fastpath._open_intent(clause)
        if intent is None:
            return None
        depends = [previous] if sequential and previous is not None else []
        tasks.append(
            {
                "tool": intent.tool,
                "arguments": intent.arguments,
                "depends_on": depends,
            }
        )
        previous = len(tasks) - 1
    distinct = {
        (task["tool"], json.dumps(task["arguments"], sort_keys=True)) for task in tasks
    }
    if len(distinct) < 2 and not any(task["depends_on"] for task in tasks):
        return None
    return tasks


def summarise(tasks: list[dict[str, Any]]) -> str:
    return ", ".join(task["tool"] for task in tasks)
