"""Multi-layer clean-room safety policy engine for DeskPilot."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable

from ..config import ExecutionMode, Platform
from ..dsl import COACH_ALLOWED, MUTATING_VERBS, ActionNode


class Decision(str, Enum):
    ALLOW = "allow"
    CONFIRM = "confirm"
    BLOCK = "block"


@dataclass(frozen=True)
class PolicyResult:
    decision: Decision
    layer: str
    reason: str


RiskScorer = Callable[[ActionNode, dict[str, Any] | None], float | None]

# Independently authored linear-time checks targeting destructive OS operations.
_POSIX_BLOCK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[;&|]\s*)rm\s+-[a-z]*r[a-z]*f", re.I),
    re.compile(r"(?:^|[;&|]\s*)mkfs(?:\.[a-z0-9]+)?\b", re.I),
    re.compile(r"\bdd\s+if=/dev/", re.I),
    re.compile(r"\bsudo\s+(?:rm|chmod|chown|mkfs|dd|shutdown|reboot)\b", re.I),
    re.compile(r"\b(?:curl|wget)\b[^\n|]{1,400}\|\s*(?:ba|z|da)?sh\b", re.I),
    re.compile(r"\bdiskutil\s+erase(?:disk|volume)\b", re.I),
)
_WINDOWS_BLOCK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[;&|]\s*)(?:remove-item|del|erase|rmdir)\b[^\n]{0,200}/s\b", re.I),
    re.compile(r"\b(?:diskpart|bcdedit|vssadmin)\b", re.I),
    re.compile(r"\bclear-disk\b|\bformat-volume\b|\bstop-computer\b", re.I),
    re.compile(r"\bset-mppreference\b[^\n]{0,200}-disable", re.I),
    re.compile(r"\bpowershell(?:\.exe)?\b[^\n]{0,120}-(?:enc|encodedcommand)\b", re.I),
    re.compile(r"\breg(?:\.exe)?\s+delete\b", re.I),
    re.compile(r"\biex\s*\(", re.I),
)

_SENSITIVE_TERMS = frozenset(
    {
        "delete",
        "remove",
        "erase",
        "destroy",
        "pay",
        "purchase",
        "checkout",
        "transfer",
        "send",
        "publish",
        "deploy",
        "uninstall",
        "reset",
        "revoke",
        "password",
        "passcode",
        "credential",
        "secret",
        "token",
        "sign out",
        "log out",
        "format",
    }
)
_BACKOUT_TERMS = frozenset({"cancel", "dismiss", "close", "no", "back"})
_SAFE_TEXT_ROLES = frozenset({"textfield", "searchfield", "edit", "textbox", "searchbox"})

_CLOSE_CHORDS_MAC: tuple[frozenset[str], ...] = (frozenset({"cmd", "q"}), frozenset({"cmd", "w"}))
_CLOSE_CHORDS_WIN: tuple[frozenset[str], ...] = (frozenset({"alt", "f4"}), frozenset({"ctrl", "w"}))
_DELETE_CHORDS: tuple[frozenset[str], ...] = (
    frozenset({"shift", "delete"}),
    frozenset({"cmd", "backspace"}),
)
_SYSTEM_RESTRICTED_CHORDS: tuple[frozenset[str], ...] = (
    frozenset({"ctrl", "alt", "delete"}),
    frozenset({"ctrl", "cmd", "q"}),
    frozenset({"alt", "tab"}),
    frozenset({"cmd", "tab"}),
    frozenset({"win"}),
)


def normalize_untrusted_text(text: str) -> str:
    """Fold compatibility Unicode and remove zero-width/format characters."""
    decomposed = unicodedata.normalize("NFKC", text)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Cf")


def fence_untrusted(label: str, text: str, max_chars: int = 2000) -> str:
    """Wrap untrusted screen/memory text inside unambiguous delimiters."""
    body = text[:max_chars].replace("[[", "").replace("]]", "")
    return f"[[UNTRUSTED:{label}]]\n{body}\n[[END:{label}]]"


def _contains_term(text: str, terms: frozenset[str]) -> str | None:
    low = normalize_untrusted_text(text).lower()
    for term in terms:
        if re.search(rf"\b{re.escape(term)}\b", low):
            return term
    return None


def _is_blocked_text(text: str, platform: Platform) -> str | None:
    norm = normalize_untrusted_text(text)
    patterns = _POSIX_BLOCK_PATTERNS + (_WINDOWS_BLOCK_PATTERNS if platform == Platform.WINDOWS else ())
    for rx in patterns:
        if rx.search(norm):
            return rx.pattern
    return None


def evaluate_action(
    action: ActionNode,
    *,
    mode: ExecutionMode,
    platform: Platform,
    target_element: dict[str, Any] | None = None,
    confirmations_enabled: bool = True,
    risk_scorer: RiskScorer | None = None,
    risk_confirm_threshold: float = 2.0,
) -> PolicyResult:
    """Run the ordered multi-layer safety evaluation for a single parsed action."""
    # Layer 0: Coach mode strictly forbids all mutating verbs.
    if mode == ExecutionMode.COACH and action.verb not in COACH_ALLOWED:
        return PolicyResult(Decision.BLOCK, "mode_guard", f"'{action.verb}' is blocked in coach mode")

    if action.verb not in MUTATING_VERBS:
        return PolicyResult(Decision.ALLOW, "non_mutating", "read-only or visual action")

    # Layer 1: Hard blocklist on typed/filled text.
    if action.verb in {"input", "fill"}:
        text = str(action.args.get("text", ""))
        matched = _is_blocked_text(text, platform)
        if matched is not None:
            return PolicyResult(Decision.BLOCK, "hard_blocklist", "destructive shell/system command denied")

    # Layer 2: Mandatory confirmation rules (always enforced for close/delete chords).
    if action.verb == "chord":
        chord = frozenset(action.args.get("keys", ()))
        if mode == ExecutionMode.SILENT and chord in _SYSTEM_RESTRICTED_CHORDS:
            return PolicyResult(Decision.BLOCK, "silent_scope", "system-wide shortcut blocked in silent mode")
        close_set = _CLOSE_CHORDS_MAC if platform == Platform.MACOS else _CLOSE_CHORDS_WIN
        if chord in close_set or chord in _DELETE_CHORDS:
            return PolicyResult(Decision.CONFIRM, "mandatory_confirm", "closing or deleting shortcut requires approval")

    if action.verb in {"input", "fill"}:
        text = str(action.args.get("text", ""))
        if "\n" in text or "\r" in text:
            if confirmations_enabled:
                return PolicyResult(Decision.CONFIRM, "multiline_text", "multi-line text can submit forms/messages")

    # Never act on secure/password elements even if upstream missed it.
    if target_element and target_element.get("is_password") is True:
        return PolicyResult(Decision.BLOCK, "secure_field", "password/credential elements cannot be targeted")

    # Layer 3: Deterministic element/dialog sensitive-word floor.
    if target_element:
        label = " ".join(
            str(target_element.get(k, "")) for k in ("name", "placeholder", "tooltip") if target_element.get(k)
        )
        dialog = str(target_element.get("dialog_context", ""))
        if not _contains_term(label, _BACKOUT_TERMS):
            hit = _contains_term(f"{label} {dialog}", _SENSITIVE_TERMS)
            if hit is not None and confirmations_enabled:
                return PolicyResult(
                    Decision.CONFIRM,
                    "sensitive_floor",
                    f"target references sensitive action keyword '{hit}'",
                )

    # Layer 4: Safe low-latency fast-path for ordinary single-line text fields.
    if action.verb == "fill" and target_element:
        role = str(target_element.get("role", "")).lower()
        name = str(target_element.get("name", "")).strip()
        dialog = str(target_element.get("dialog_context", "")).strip()
        text = str(action.args.get("text", ""))
        if role in _SAFE_TEXT_ROLES and name and not dialog and "\n" not in text and "\r" not in text:
            return PolicyResult(Decision.ALLOW, "fast_path", "plain single-line text into ordinary named field")

    # Layer 5: Optional AI verifier risk score (fail-closed if invalid/error).
    if risk_scorer is not None:
        try:
            score = risk_scorer(action, target_element)
        except Exception:
            return PolicyResult(Decision.CONFIRM, "verifier_error", "risk verifier failed; failing closed")
        if score is None or not (0.0 <= score <= 4.0):
            return PolicyResult(Decision.CONFIRM, "verifier_malformed", "invalid verifier score; failing closed")
        if score >= risk_confirm_threshold and confirmations_enabled:
            return PolicyResult(Decision.CONFIRM, "verifier_risk", f"verifier risk score {score:.1f} requires approval")

    return PolicyResult(Decision.ALLOW, "default_allow", "passed all active safety layers")
