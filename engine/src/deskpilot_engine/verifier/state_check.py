"""Post-action state verification helpers (stop blindly trusting LLM 'complete' claims)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class StateCheckResult:
    verified: bool
    reason: str


def verify_app_opened(expected_exe_hint: str, open_exes: list[str]) -> StateCheckResult:
    """Verify at least one visible window matches the launched application hint."""
    hint = expected_exe_hint.strip().lower().removesuffix(".exe")
    if not hint:
        return StateCheckResult(verified=False, reason="empty_expected_app")
    for exe in open_exes:
        norm = exe.strip().lower().removesuffix(".exe")
        if norm == hint or hint in norm:
            return StateCheckResult(verified=True, reason=f"matched_open_app:{exe}")
    return StateCheckResult(verified=False, reason=f"app_not_visible:{expected_exe_hint}")


def verify_app_closed(closed_exe_hint: str, open_exes: list[str]) -> StateCheckResult:
    """Verify the target application no longer appears in visible windows."""
    hint = closed_exe_hint.strip().lower().removesuffix(".exe")
    if not hint:
        return StateCheckResult(verified=False, reason="empty_expected_app")
    for exe in open_exes:
        norm = exe.strip().lower().removesuffix(".exe")
        if norm == hint:
            return StateCheckResult(verified=False, reason=f"still_open:{exe}")
    return StateCheckResult(verified=True, reason=f"confirmed_closed:{closed_exe_hint}")


def verify_window_title_contains(expected_substring: str, current_title: str) -> StateCheckResult:
    """Verify the active window title reflects an expected navigation (e.g. 'Gmail', 'YouTube')."""
    exp = expected_substring.strip().lower()
    if not exp:
        return StateCheckResult(verified=False, reason="empty_expected_title")
    if exp in current_title.strip().lower():
        return StateCheckResult(verified=True, reason=f"title_matched:{expected_substring}")
    return StateCheckResult(verified=False, reason=f"title_mismatch:{expected_substring}")
