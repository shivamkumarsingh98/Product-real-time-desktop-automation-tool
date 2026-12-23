"""Zero-dependency fuzzy and phonetic resolver for noisy offline STT desktop commands."""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable
from dataclasses import dataclass

# Common offline Whisper mishearings observed on Windows English commands.
_STT_PHONETIC_FIXES: dict[str, str] = {
    "not bad": "notepad",
    "note pad": "notepad",
    "pint": "paint",
    "dexer": "excel",
    "exel": "excel",
    "gamble": "camera",
    "words": "word",
    "word step": "wordpad",
}

_KNOWN_APPS: tuple[str, ...] = (
    "notepad",
    "paint",
    "calculator",
    "excel",
    "word",
    "powerpoint",
    "chrome",
    "edge",
    "whatsapp",
    "camera",
    "calendar",
    "settings",
    "explorer",
    "vscode",
)

_VERB_PREFIX_RE = re.compile(r"^(open|close|quit|exit|minimize|minimise|maximize|maximise)\s+(.+)$", re.I)


@dataclass(frozen=True)
class FuzzyMatch:
    text: str
    score: float
    reason: str


def normalize_app_name(raw_name: str, *, extra_apps: Iterable[str] = (), min_score: float = 0.72) -> FuzzyMatch | None:
    """Resolve a noisy spoken app name against known apps + optional dynamic lexicon."""
    cleaned = raw_name.strip().lower().strip(".!?,;")
    if not cleaned:
        return None
    if cleaned in _STT_PHONETIC_FIXES:
        return FuzzyMatch(text=_STT_PHONETIC_FIXES[cleaned], score=0.95, reason="phonetic_alias")

    candidates = list(dict.fromkeys([*_KNOWN_APPS, *(a.strip().lower() for a in extra_apps if a.strip())]))
    if cleaned in candidates:
        return FuzzyMatch(text=cleaned, score=1.0, reason="exact")

    matches = difflib.get_close_matches(cleaned, candidates, n=1, cutoff=min_score)
    if not matches:
        return None
    best = matches[0]
    ratio = difflib.SequenceMatcher(None, cleaned, best).ratio()
    return FuzzyMatch(text=best, score=round(ratio, 3), reason="fuzzy")


def normalize_command(text: str, *, extra_apps: Iterable[str] = (), min_score: float = 0.72) -> FuzzyMatch | None:
    """Rewrite noisy '<verb> <app>' STT transcripts (e.g. 'close gamble' -> 'close camera')."""
    s = text.strip().strip(".!?")
    m = _VERB_PREFIX_RE.match(s)
    if not m:
        return None
    verb = m.group(1).lower()
    raw_target = m.group(2).strip()
    app_match = normalize_app_name(raw_target, extra_apps=extra_apps, min_score=min_score)
    if app_match is None:
        return None
    rewritten = f"{verb} {app_match.text}"
    if rewritten.lower() == s.lower():
        return FuzzyMatch(text=rewritten, score=1.0, reason="exact")
    return FuzzyMatch(text=rewritten, score=app_match.score, reason=app_match.reason)
