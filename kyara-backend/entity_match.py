"""Universal intelligent name, text, and entity matching engine for KYARA.

Provides case-insensitive Unicode normalization, Damerau-Levenshtein edit
distance, token-level and order-insensitive matching, phonetic/consonant-skeleton
similarity, context/recency weighting, and confidence-based decisions
(HIGH / MEDIUM / LOW) across all KYARA subsystems.
"""

from __future__ import annotations

import difflib
import re
import time
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Iterable

# Confidence thresholds (calibrated for short names, app names, files, tabs, commands)
HIGH_SCORE_THRESHOLD = 0.84
HIGH_MARGIN_THRESHOLD = 0.10
MEDIUM_SCORE_THRESHOLD = 0.56

_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]")
_SPACE_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_REPEAT_RE = re.compile(r"(.)\1+")


def normalize_text(text: str, strip_punct: bool = False) -> str:
    """Normalize text with NFKC, invisible-char removal, casefolding, and space collapse."""
    s = unicodedata.normalize("NFKC", str(text or ""))
    s = _INVISIBLE_RE.sub("", s).replace("\xa0", " ")
    # Strip combining marks (accents) so diacritic variants match cleanly
    s = "".join(
        ch for ch in unicodedata.normalize("NFKD", s)
        if not unicodedata.combining(ch)
    )
    s = s.casefold()
    if strip_punct:
        s = _PUNCT_RE.sub(" ", s)
    return _SPACE_RE.sub(" ", s).strip()


def normalize_tokens(text: str) -> list[str]:
    """Return normalized alphanumeric/word tokens in order."""
    return _TOKEN_RE.findall(normalize_text(text, strip_punct=True))


def collapse_repeats(text: str) -> str:
    """Collapse consecutive repeated characters (e.g. 'soohrrab' -> 'sohrab')."""
    return _REPEAT_RE.sub(r"\1", text)


def phonetic_key(text: str) -> str:
    """Lightweight language-agnostic phonetic & consonant-skeleton key.

    Handles common typing/STT confusions and missing vowels:
    'sohrab' / 'sohrb' / 'soharb' -> 'shrb'
    'rahul' / 'rahlu' -> 'rhl'
    'youtube' / 'youtub' -> 'ytb'
    'notepad' / 'notepd' -> 'ntpd'
    """
    s = normalize_text(text, strip_punct=True)
    if not s:
        return ""
    s = collapse_repeats(s)
    # Normalize common phonetic clusters
    for src, dst in (
        ("ph", "f"),
        ("ck", "k"),
        ("qu", "k"),
        ("q", "k"),
        ("w", "v"),
        ("z", "s"),
        ("x", "ks"),
        ("ee", "i"),
        ("oo", "u"),
        ("aa", "a"),
    ):
        s = s.replace(src, dst)
    tokens = s.split()
    out: list[str] = []
    for tok in tokens:
        if len(tok) <= 2:
            out.append(tok)
            continue
        # Keep leading character (even if vowel) + all consonants after it
        head = tok[0]
        rest = "".join(ch for ch in tok[1:] if ch not in "aeiouy")
        out.append(head + rest)
    return " ".join(out)


def damerau_levenshtein(a: str, b: str) -> int:
    """Optimal string alignment / Damerau-Levenshtein distance.

    Counts insertions, deletions, substitutions, and adjacent transpositions
    each as cost 1 (e.g., 'soharb' <-> 'sohrab' has distance 1).
    """
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if la == 0:
        return lb
    if lb == 0:
        return la
    d = [[0] * (lb + 1) for _ in range(la + 1)]
    for i in range(la + 1):
        d[i][0] = i
    for j in range(lb + 1):
        d[0][j] = j
    for i in range(1, la + 1):
        ai = a[i - 1]
        for j in range(1, lb + 1):
            bj = b[j - 1]
            cost = 0 if ai == bj else 1
            val = min(
                d[i - 1][j] + 1,      # deletion
                d[i][j - 1] + 1,      # insertion
                d[i - 1][j - 1] + cost,  # substitution
            )
            if i > 1 and j > 1 and ai == b[j - 2] and a[i - 2] == bj:
                val = min(val, d[i - 2][j - 2] + cost)  # transposition
            d[i][j] = val
    return d[la][lb]


def edit_similarity(a: str, b: str) -> float:
    """Similarity in [0.0, 1.0] combining Damerau-Levenshtein and SequenceMatcher."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    max_len = max(len(a), len(b))
    dl_sim = max(0.0, 1.0 - (damerau_levenshtein(a, b) / max_len))
    seq_sim = difflib.SequenceMatcher(None, a, b).ratio()
    return 0.65 * dl_sim + 0.35 * seq_sim


@dataclass
class CandidateMatch:
    label: str
    score: float
    match_kind: str
    value: Any = None
    exact: bool = False
    signals: dict[str, float] = field(default_factory=dict)


@dataclass
class MatchDecision:
    query: str
    confidence: str  # "HIGH" | "MEDIUM" | "LOW"
    best: CandidateMatch | None
    candidates: list[CandidateMatch]
    ambiguous: bool = False
    reason: str = ""

    def candidate_labels(self, limit: int = 6) -> list[str]:
        return [c.label for c in self.candidates[:limit]]


class RecentEntityMemory:
    """Bounded per-domain LRU of recently selected entities for tie-breaking."""

    def __init__(self, max_per_domain: int = 40) -> None:
        self._max = max_per_domain
        self._domains: dict[str, OrderedDict[str, float]] = {}

    def record(self, domain: str, label: str) -> None:
        norm = normalize_text(label)
        if not domain or not norm:
            return
        bucket = self._domains.setdefault(domain, OrderedDict())
        bucket[norm] = time.time()
        bucket.move_to_end(norm)
        while len(bucket) > self._max:
            bucket.popitem(last=False)

    def boost(self, domain: str, label: str) -> float:
        bucket = self._domains.get(domain)
        if not bucket:
            return 0.0
        norm = normalize_text(label)
        if norm in bucket:
            return 0.04
        return 0.0


recent_entities = RecentEntityMemory()


def score_candidate(
    query: str,
    candidate: str | dict[str, Any],
    *,
    domain: str = "",
    recent_boost: float = 0.0,
) -> CandidateMatch:
    """Score a single candidate against query using multi-signal similarity."""
    if isinstance(candidate, dict):
        label = str(candidate.get("label") or candidate.get("name") or "")
        value = candidate.get("value", candidate)
        aliases = [str(a) for a in (candidate.get("aliases") or []) if a]
        preview_only = bool(candidate.get("preview_only", False))
        learned_boost = float(candidate.get("learned_boost", 0.0))
        ctx_boost = float(candidate.get("context_boost", 0.0))
    else:
        label = str(candidate or "")
        value = candidate
        aliases = []
        preview_only = False
        learned_boost = 0.0
        ctx_boost = 0.0

    best_score, best_kind, exact, signals = _score_pair(query, label)
    for alias in aliases:
        sc, kd, ex, sig = _score_pair(query, alias)
        if sc > best_score:
            best_score, best_kind, exact, signals = sc, f"alias:{kd}", ex, sig

    if domain and not recent_boost:
        recent_boost = recent_entities.boost(domain, label)

    if preview_only:
        # Message previews must never masquerade as chat-title matches
        best_score = min(best_score, 0.35)
        best_kind = "preview_only"
        exact = False
    else:
        best_score = min(1.0, best_score + recent_boost + learned_boost + ctx_boost)

    signals["final"] = round(best_score, 4)
    return CandidateMatch(
        label=label,
        score=round(best_score, 4),
        match_kind=best_kind,
        value=value,
        exact=exact,
        signals=signals,
    )


def _score_pair(query: str, target: str) -> tuple[float, str, bool, dict[str, float]]:
    q_norm = normalize_text(query)
    t_norm = normalize_text(target)
    q_clean = normalize_text(query, strip_punct=True)
    t_clean = normalize_text(target, strip_punct=True)

    if not q_clean or not t_clean:
        return 0.0, "empty", False, {}

    # 1. Exact normalized match
    if q_norm == t_norm or q_clean == t_clean:
        return 1.0, "exact_normalized", True, {"exact": 1.0}

    # 2. Collapsed repeated letters exact match ('soohrab' == 'sohrab')
    q_col = collapse_repeats(q_clean)
    t_col = collapse_repeats(t_clean)
    if q_col == t_col:
        return 0.96, "collapsed_repeats", False, {"collapsed": 0.96}

    q_toks = normalize_tokens(query)
    t_toks = normalize_tokens(target)

    # 3. Multi-word reversed order exact token match ('ali sohrab' == 'sohrab ali')
    if len(q_toks) > 1 and sorted(q_toks) == sorted(t_toks):
        return 0.94, "reordered_tokens", False, {"reordered": 0.94}

    # 4. Whole-token / prefix / substring signals
    prefix_score = 0.0
    if t_clean.startswith(q_clean) and len(q_clean) >= 3:
        ratio = len(q_clean) / max(len(t_clean), 1)
        prefix_score = 0.82 + 0.13 * ratio
    elif q_clean in t_toks:
        # Exact match on first or last name in a multi-word contact ('sohrab' in 'md sohrab ali')
        prefix_score = 0.89 if len(t_toks) <= 3 else 0.85
    elif len(q_clean) >= 4 and q_clean in t_clean:
        prefix_score = 0.78

    # 5. Edit distance (whole string + collapsed repeats)
    ed_full = edit_similarity(q_clean, t_clean)
    ed_col = edit_similarity(q_col, t_col)
    ed_score = max(ed_full, ed_col * 0.98)

    # 6. Token-level best alignment (handles multi-word queries with typos & first/last names)
    tok_score = 0.0
    if q_toks and t_toks:
        matched_sims: list[float] = []
        for qt in q_toks:
            best_t = max(
                max(
                    edit_similarity(qt, tt),
                    edit_similarity(collapse_repeats(qt), collapse_repeats(tt)) * 0.98,
                )
                for tt in t_toks
            )
            matched_sims.append(best_t)
        avg_tok = sum(matched_sims) / len(matched_sims)
        # Mild penalty if candidate has many unmatched extra tokens
        coverage = min(1.0, len(q_toks) / max(len(t_toks), 1))
        tok_score = avg_tok * (0.88 + 0.12 * coverage)

    # 7. Phonetic / consonant-skeleton similarity
    q_ph = phonetic_key(query)
    t_ph = phonetic_key(target)
    ph_score = 0.0
    if q_ph and t_ph:
        if q_ph == t_ph:
            # Guard against very short strings over-matching
            ph_score = 0.90 if len(q_clean) >= 4 else 0.78
        else:
            ph_sim = edit_similarity(q_ph, t_ph)
            if ph_sim >= 0.75:
                ph_score = ph_sim * 0.86

    best = max(prefix_score, ed_score, tok_score, ph_score)
    # Multi-signal reinforcement when edit + phonetic both agree strongly
    if ed_score >= 0.70 and ph_score >= 0.80:
        best = max(best, min(0.95, 0.55 * ed_score + 0.45 * ph_score + 0.08))

    kind = "fuzzy"
    if best == prefix_score and prefix_score > 0:
        kind = "prefix_or_token"
    elif best == tok_score and tok_score >= ed_score:
        kind = "token_fuzzy"
    elif best == ph_score and ph_score > ed_score:
        kind = "phonetic"

    signals = {
        "prefix_token": round(prefix_score, 4),
        "edit": round(ed_score, 4),
        "token_fuzzy": round(tok_score, 4),
        "phonetic": round(ph_score, 4),
    }
    return best, kind, False, signals


def resolve_entity(
    query: str,
    candidates: Iterable[str | dict[str, Any]],
    *,
    domain: str = "",
    high_threshold: float = HIGH_SCORE_THRESHOLD,
    medium_threshold: float = MEDIUM_SCORE_THRESHOLD,
    margin_threshold: float = HIGH_MARGIN_THRESHOLD,
) -> MatchDecision:
    """Rank candidates and return a HIGH / MEDIUM / LOW confidence decision."""
    scored: list[CandidateMatch] = []
    seen: dict[str, CandidateMatch] = {}
    for cand in candidates:
        m = score_candidate(query, cand, domain=domain)
        if not m.label:
            continue
        key = normalize_text(m.label)
        prev = seen.get(key)
        if prev is None or m.score > prev.score:
            seen[key] = m

    scored = sorted(seen.values(), key=lambda c: (-c.score, len(c.label), c.label.casefold()))
    plausible = [c for c in scored if c.score >= medium_threshold]

    if not plausible:
        return MatchDecision(
            query=query,
            confidence="LOW",
            best=None,
            candidates=[],
            ambiguous=False,
            reason=f"no reliable match found for {query!r}",
        )

    top = plausible[0]
    second = plausible[1] if len(plausible) > 1 else None

    if top.exact and (second is None or not second.exact):
        return MatchDecision(
            query=query,
            confidence="HIGH",
            best=top,
            candidates=plausible,
            ambiguous=False,
            reason="normalized exact match",
        )

    if top.score >= high_threshold:
        if second is None or (top.score - second.score) >= margin_threshold:
            return MatchDecision(
                query=query,
                confidence="HIGH",
                best=top,
                candidates=plausible,
                ambiguous=False,
                reason=f"dominant {top.match_kind} match ({top.score:.2f})",
            )
        return MatchDecision(
            query=query,
            confidence="MEDIUM",
            best=top,
            candidates=plausible,
            ambiguous=True,
            reason=f"multiple close candidates ({top.label!r} vs {second.label!r})",
        )

    return MatchDecision(
        query=query,
        confidence="MEDIUM",
        best=top,
        candidates=plausible,
        ambiguous=len(plausible) > 1,
        reason=f"moderate {top.match_kind} match ({top.score:.2f}); needs confirmation",
    )


# ── Universal resolution across every supported entity domain ────────────────
#
# The resolver below is the single entry point used by WhatsApp, other
# messaging apps, files and folders, Windows applications, browser tabs,
# websites, contacts, tool names and desktop shortcuts. It never invents an
# entity: a learned correction can only PROMOTE a candidate that is already
# visible, never create one that is not.


def learned_correction(query: str, domain: str = "") -> dict[str, Any]:
    """Look up a user-approved correction for ``query`` in the persistent RuleStore.

    Returns ``{"ok": bool, "rule": dict|None, "conflict": bool}``. A conflict
    (two saved rules disagree) is reported, never silently resolved.
    """
    try:
        import learning
    except Exception:
        return {"ok": False, "rule": None, "conflict": False}
    try:
        hit = learning.store.match_sync(query, scope=domain or "", action="")
    except Exception:
        return {"ok": False, "rule": None, "conflict": False}
    if not isinstance(hit, dict):
        return {"ok": False, "rule": None, "conflict": False}
    if hit.get("conflict"):
        return {"ok": False, "rule": None, "conflict": True}
    rule = hit.get("rule")
    if not isinstance(rule, dict):
        return {"ok": False, "rule": None, "conflict": False}
    return {"ok": True, "rule": rule, "conflict": False}


def _candidate_label(candidate: Any) -> str:
    if isinstance(candidate, dict):
        return str(candidate.get("label") or candidate.get("name") or "")
    return str(candidate or "")


def resolve_universal(
    query: str,
    candidates: Iterable[str | dict[str, Any]],
    *,
    domain: str = "",
    context: str = "",
    min_confidence: str = "LOW",
) -> dict[str, Any]:
    """Resolve ``query`` against ``candidates`` with confidence and learning.

    ``candidates`` may be plain strings or dicts carrying ``label``,
    ``aliases``, ``context_boost``, ``learned_boost`` or ``preview_only``.
    A candidate flagged ``preview_only`` (a message preview) is capped low and
    can never be returned as a match — a preview is never proof that a contact
    exists.

    The returned dict always carries: ok, confidence, best, candidates,
    ambiguous, reason, normalized_query, corrected_query, learned_rule_id.
    """
    raw_query = str(query or "").strip()
    norm_query = normalize_text(raw_query)
    if not norm_query:
        return {
            "ok": False,
            "confidence": "LOW",
            "best": None,
            "best_label": "",
            "candidates": [],
            "ambiguous": False,
            "reason": "empty query",
            "normalized_query": norm_query,
            "corrected_query": "",
            "learned_rule_id": "",
            "context": context,
            "domain": domain,
        }

    labels = [_candidate_label(c) for c in candidates]
    labels = [label for label in labels if label]

    # 1. User-approved learned correction. It may only PROMOTE a candidate
    #    that already exists in the visible set.
    corrected_query = raw_query
    learned_rule_id = ""
    learn = learned_correction(raw_query, domain)
    if learn.get("ok"):
        rule = learn.get("rule") or {}
        suggestion = str(rule.get("correct") or "").strip()
        if suggestion and normalize_text(suggestion) != norm_query:
            trial = resolve_entity(suggestion, candidates, domain=domain)
            if trial.best is not None and trial.confidence == "HIGH":
                return {
                    "ok": True,
                    "confidence": "HIGH",
                    "best": trial.best,
                    "best_label": trial.best.label,
                    "candidates": [c.label for c in trial.candidates],
                    "ambiguous": False,
                    "reason": f"user-approved correction {rule.get('id', '')} applied".strip(),
                    "normalized_query": norm_query,
                    "corrected_query": suggestion,
                    "learned_rule_id": str(rule.get("id") or ""),
                    "context": context,
                    "domain": domain,
                }
            corrected_query = suggestion

    # 2. Normal matching.
    decision = resolve_entity(raw_query, candidates, domain=domain)

    # 3. The corrected spelling may still resolve cleanly even when it is not
    #    a HIGH match on its own (e.g. a learned rule that only fixes spacing).
    if decision.confidence == "LOW" and normalize_text(corrected_query) != norm_query:
        alt = resolve_entity(corrected_query, candidates, domain=domain)
        if alt.best is not None and alt.confidence != "LOW":
            decision = alt
            corrected_query = corrected_query

    confidence = decision.confidence
    order = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}
    if order.get(confidence, 0) < order.get(min_confidence, 0):
        confidence = min_confidence

    return {
        "ok": decision.best is not None and confidence != "LOW",
        "confidence": confidence,
        "best": decision.best,
        "best_label": decision.best.label if decision.best else "",
        "candidates": [c.label for c in decision.candidates],
        "ambiguous": bool(decision.ambiguous),
        "reason": decision.reason,
        "normalized_query": norm_query,
        "corrected_query": corrected_query,
        "learned_rule_id": learned_rule_id,
        "context": context,
        "domain": domain,
    }

