"""Multi-layer clean-room safety policy engine for DeskPilot."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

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

# Independently authored linear-time checks targeting destructive OS commands.
_POSIX_BLOCK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[;&|]\s*)rm\s+-[a-z]*(?:rf|fr)\b", re.I),
    re.compile(r"(?:^|[;&|]\s*)mkfs(?:\.[a-z0-9]+)?\b", re.I),
    re.compile(r"\bdd\s+if=/dev/", re.I),
    re.compile(r"\bsudo\s+(?:rm|chmod|chown|mkfs|dd|shutdown|reboot)\b", re.I),
    re.compile(r"\b(?:curl|wget)\b[^\n|]{1,400}\|\s*(?:ba|z|da)?sh\b", re.I),
    re.compile(r"\bdiskutil\s+erase(?:disk|volume)\b", re.I),
)
_WINDOWS_BLOCK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[;&|]\s*)(?:remove-item|del|erase|rmdir|rd)\b[^\n]{0,200}(?:/s\b|-recurse\b)", re.I),
    re.compile(r"\b(?:diskpart|bcdedit|vssadmin|mshta)\b", re.I),
    re.compile(r"\bshutdown(?:\.exe)?\s+/[sr]\b", re.I),
    re.compile(r"\bclear-disk\b|\bformat-volume\b|\bstop-computer\b", re.I),
    re.compile(r"\bformat(?:\.com|\.exe)?\s+[a-z]:", re.I),
    re.compile(r"\bset-mppreference\b[^\n]{0,200}-disable", re.I),
    re.compile(r"\bpowershell(?:\.exe)?\b[^\n]{0,160}-(?:e|ec|enc|encodedcommand)\b", re.I),
    re.compile(r"\b(?:iwr|invoke-webrequest|irm|invoke-restmethod)\b[^\n|]{1,400}\|\s*(?:iex|invoke-expression)\b", re.I),
    re.compile(r"\breg(?:\.exe)?\s+delete\b", re.I),
    re.compile(r"\bcertutil(?:\.exe)?\b[^\n]{0,200}-urlcache\b", re.I),
    re.compile(r"\bnet(?:\.exe)?\s+user\b", re.I),
    re.compile(r"\biex\s*\(", re.I),
)

_SENSITIVE_TERMS = frozenset(
    {
        "delete",
        "remove",
        "erase",
        "destroy",
        "wipe",
        "overwrite",
        "terminate",
        "don't save",
        "dont save",
        "discard",
        "replace",
        "pay",
        "purchase",
        "buy",
        "checkout",
        "transfer",
        "send",
        "submit",
        "confirm",
        "publish",
        "deploy",
        "install",
        "allow",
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
# Only exact standalone backout labels skip dialog risk confirmation (never "No, delete my account").
_EXACT_BACKOUT_LABELS = frozenset({"cancel", "dismiss", "close", "no", "back", "no, cancel", "keep"})
_SAFE_TEXT_ROLES = frozenset({"textfield", "searchfield", "edit", "textbox", "searchbox"})
_SENSITIVE_LAUNCH_APPS = frozenset(
    {"cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe", "regedit", "regedit.exe", "mshta", "certutil", "wscript", "cscript"}
)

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


def _is_exact_backout(label: str) -> bool:
    norm = " ".join(normalize_untrusted_text(label).lower().strip(" .!?").split())
    return norm in _EXACT_BACKOUT_LABELS


def _is_blocked_text(text: str, platform: Platform) -> str | None:
    norm = normalize_untrusted_text(text)
    patterns = _POSIX_BLOCK_PATTERNS + (_WINDOWS_BLOCK_PATTERNS if platform == Platform.WINDOWS else ())
    # Strip PowerShell backtick obfuscation (e.g. `Re`mo`ve-Item`) for Windows checks.
    candidates = (norm, norm.replace("`", "")) if platform == Platform.WINDOWS and "`" in norm else (norm,)
    for cand in candidates:
        for rx in patterns:
            if rx.search(cand):
                return rx.pattern
    return None


def element_at_point(elements: Sequence[dict[str, Any]], x: int, y: int) -> dict[str, Any] | None:
    """Return the first element whose bounds contain pixel coordinate (x, y)."""
    for el in elements:
        b = el.get("bounds")
        if isinstance(b, (list, tuple)) and len(b) == 4:
            bx, by, bw, bh = b
            if bx <= x <= bx + bw and by <= y <= by + bh:
                return el
    return None


def _focused_element(elements: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    for el in elements:
        if el.get("focused") is True:
            return el
    return None


def evaluate_action(
    action: ActionNode,
    *,
    mode: ExecutionMode,
    platform: Platform,
    target_element: dict[str, Any] | None = None,
    elements: Sequence[dict[str, Any]] = (),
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

    # Resolve target element for pixel clicks and Enter/Space presses so the safety floor applies.
    effective_target = target_element
    if effective_target is None and elements:
        if action.verb == "pointer_tap":
            effective_target = element_at_point(elements, int(action.args.get("x", -1)), int(action.args.get("y", -1)))
        elif action.verb == "chord":
            keys = set(action.args.get("keys", ()))
            if keys in ({"enter"}, {"space"}):
                effective_target = _focused_element(elements)

    # Layer 1: Hard blocklist on typed/filled text.
    if action.verb in {"input", "fill"}:
        text = str(action.args.get("text", ""))
        if _is_blocked_text(text, platform) is not None:
            return PolicyResult(Decision.BLOCK, "hard_blocklist", "destructive shell/system command denied")

    # Layer 2: Risky launch / close_app rules.
    if action.verb == "launch":
        target_raw = str(action.args.get("text", "")).strip().lower()
        base_name = target_raw.replace("\\", "/").rsplit("/", 1)[-1]
        if base_name in _SENSITIVE_LAUNCH_APPS and confirmations_enabled:
            return PolicyResult(Decision.CONFIRM, "sensitive_launch", f"launching '{base_name}' requires confirmation")

    if action.verb == "close_app":
        if confirmations_enabled:
            return PolicyResult(Decision.CONFIRM, "close_app_confirm", "closing an application requires confirmation")

    # Layer 3: Mandatory confirmation chords.
    if action.verb == "chord":
        chord = frozenset(action.args.get("keys", ()))
        if mode == ExecutionMode.SILENT and chord in _SYSTEM_RESTRICTED_CHORDS:
            return PolicyResult(Decision.BLOCK, "silent_scope", "system-wide shortcut blocked in silent mode")
        close_set = _CLOSE_CHORDS_MAC if platform == Platform.MACOS else _CLOSE_CHORDS_WIN
        if chord in close_set or chord in _DELETE_CHORDS:
            return PolicyResult(Decision.CONFIRM, "mandatory_confirm", "closing or deleting shortcut requires approval")

    if action.verb in {"input", "fill"}:
        text = str(action.args.get("text", ""))
        if ("\n" in text or "\r" in text) and confirmations_enabled:
            return PolicyResult(Decision.CONFIRM, "multiline_text", "multi-line text can submit forms/messages")

    # Never act on secure/password elements.
    if effective_target and effective_target.get("is_password") is True:
        return PolicyResult(Decision.BLOCK, "secure_field", "password/credential elements cannot be targeted")

    # Layer 4: Deterministic element/dialog sensitive-word floor.
    if effective_target:
        label = " ".join(
            str(effective_target.get(k, "")) for k in ("name", "placeholder", "tooltip") if effective_target.get(k)
        )
        dialog = str(effective_target.get("dialog_context", ""))
        if not _is_exact_backout(label):
            hit = _contains_term(f"{label} {dialog}", _SENSITIVE_TERMS)
            if hit is not None and confirmations_enabled:
                return PolicyResult(
                    Decision.CONFIRM,
                    "sensitive_floor",
                    f"target references sensitive action keyword '{hit}'",
                )

    # Layer 5: Safe low-latency fast-path for ordinary single-line text fields.
    if action.verb == "fill" and effective_target:
        role = str(effective_target.get("role", "")).lower()
        name = str(effective_target.get("name", "")).strip()
        dialog = str(effective_target.get("dialog_context", "")).strip()
        text = str(action.args.get("text", ""))
        if role in _SAFE_TEXT_ROLES and name and not dialog and "\n" not in text and "\r" not in text:
            return PolicyResult(Decision.ALLOW, "fast_path", "plain single-line text into ordinary named field")

    # Layer 6: Optional AI verifier risk score (fail-closed if invalid/error).
    if risk_scorer is not None:
        try:
            score = risk_scorer(action, effective_target)
        except Exception:
            return PolicyResult(Decision.CONFIRM, "verifier_error", "risk verifier failed; failing closed")
        if score is None or not (0.0 <= score <= 4.0):
            return PolicyResult(Decision.CONFIRM, "verifier_malformed", "invalid verifier score; failing closed")
        if score >= risk_confirm_threshold and confirmations_enabled:
            return PolicyResult(Decision.CONFIRM, "verifier_risk", f"verifier risk score {score:.1f} requires approval")

    return PolicyResult(Decision.ALLOW, "default_allow", "passed all active safety layers")
