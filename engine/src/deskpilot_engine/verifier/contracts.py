"""Typed fast verifier contract and offline heuristic fallback."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol, runtime_checkable

from ..dsl import ActionNode


class CheckKind(str, Enum):
    IS_ADDRESSED = "is_addressed"
    TARGET_MATCH = "target_match"
    GOAL_REACHED = "goal_reached"
    ACTION_RISK = "action_risk"
    PLAN_INVALID = "plan_invalid"


class VerifierError(ValueError):
    """Raised when a verifier returns an incomplete or out-of-range answer."""


@dataclass(frozen=True)
class VerifierResult:
    kind: CheckKind
    probability: float | None = None
    score: float | None = None
    choice: str | None = None
    backend: str = "offline_heuristic"


@runtime_checkable
class FastVerifier(Protocol):
    name: str

    def score_risk(self, action: ActionNode, element: dict[str, Any] | None) -> float: ...
    def is_addressed(self, transcript: str) -> VerifierResult: ...
    def goal_reached(self, goal: str, observation_text: str) -> VerifierResult: ...


_HIGH_RISK_WORDS = ("delete", "remove", "pay", "transfer", "send", "purchase", "format", "uninstall", "wipe")
_HIGH_RISK_RE = re.compile(r"\b(?:" + "|".join(_HIGH_RISK_WORDS) + r")\b", re.I)


class OfflineHeuristicVerifier:
    """Zero-network deterministic verifier used when no cloud decider is configured."""

    name = "offline:heuristic"

    def score_risk(self, action: ActionNode, element: dict[str, Any] | None) -> float:
        haystack = action.raw
        if element:
            haystack += " " + str(element.get("name", ""))
            haystack += " " + str(element.get("dialog_context", ""))
        if _HIGH_RISK_RE.search(haystack):
            return 3.5
        return 0.5

    def is_addressed(self, transcript: str) -> VerifierResult:
        cleaned = transcript.strip()
        prob = 0.85 if len(cleaned.split()) >= 2 else 0.35
        return VerifierResult(kind=CheckKind.IS_ADDRESSED, probability=prob, backend=self.name)

    def goal_reached(self, goal: str, observation_text: str) -> VerifierResult:
        g_tokens = {t for t in goal.lower().split() if len(t) > 2}
        obs = observation_text.lower()
        if not g_tokens:
            return VerifierResult(kind=CheckKind.GOAL_REACHED, probability=0.5, backend=self.name)
        hits = sum(1 for t in g_tokens if t in obs)
        return VerifierResult(kind=CheckKind.GOAL_REACHED, probability=hits / len(g_tokens), backend=self.name)
