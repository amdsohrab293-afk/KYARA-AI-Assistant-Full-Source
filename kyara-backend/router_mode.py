"""Lightweight request-mode classification: normal | focus | research.

Heuristic first: no model call for simple messages. A cheap LLM fallback runs
only for long, structurally ambiguous messages that scored zero on every
heuristic, with a short timeout and a normal-mode default on any failure.
"""

from __future__ import annotations

import re
from typing import Literal

Mode = Literal["normal", "focus", "research"]

_RESEARCH_RE = re.compile(
    r"\b(research|deep dive|deep.research|news|compare|comparison|versus|\bvs\b|sources?|cite|citation)\b",
    re.IGNORECASE,
)
_FOCUS_RE = re.compile(
    r"\b(design|architect|architecture|implement|build|create|develop|refactor|optimi[sz]e|"
    r"debug|step.by.step|in detail|detailed|comprehensive|thorough|explain (how|why|in depth)|"
    r"write (a|an) (essay|report|documentation|guide|plan)|blueprint|roadmap|strategy|"
    r"multi.step|framework|module|code)\b",
    re.IGNORECASE,
)
_FOLLOWUP_RE = re.compile(
    r"^(and|also|what about|how about|more|continue|go on|expand|elaborate|why|so)\b|[\w]+\?",
    re.IGNORECASE,
)


def classify(message: str, last_research: bool = False) -> Mode:
    text = (message or "").strip()
    if not text:
        return "normal"
    explicit = re.match(r"^(?:kyara[,: ]*)?(?:research|deep research|do research)\b", text, re.IGNORECASE)
    if explicit:
        return "research"

    research_hits = len(_RESEARCH_RE.findall(text))
    focus_hits = len(_FOCUS_RE.findall(text))
    longish = len(text) > 220
    multi_part = text.count("?") >= 2 or text.count(" and ") >= 3

    if research_hits >= 2 or (research_hits == 1 and (longish or multi_part)):
        return "research"
    if focus_hits >= 2 or (focus_hits == 1 and (longish or multi_part)):
        return "focus"
    if focus_hits == 1 and not research_hits:
        return "focus"

    # NOTE: no sticky auto-research after a past report — the previous rule
    # ("last_research and short question -> research") kept every later short
    # question in research mode for the whole session. Research now runs only
    # from explicit wording or the UI toggle.
    return "normal"


def is_followup(message: str) -> bool:
    text = (message or "").strip()
    return bool(text) and len(text.split()) <= 10 and bool(_FOLLOWUP_RE.match(text))
