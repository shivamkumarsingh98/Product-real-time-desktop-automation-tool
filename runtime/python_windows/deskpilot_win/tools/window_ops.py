"""Deterministic Win32 window state control via ShowWindow (no fragile Win+Down guessing)."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass

from ..win32_types import is_windows

SW_MINIMIZE = 6
SW_MAXIMIZE = 3
SW_RESTORE = 9

_ACTION_TO_CMD: dict[str, int] = {
    "minimize": SW_MINIMIZE,
    "minimise": SW_MINIMIZE,
    "maximize": SW_MAXIMIZE,
    "maximise": SW_MAXIMIZE,
    "restore": SW_RESTORE,
}


@dataclass(frozen=True)
class WindowOpResult:
    ok: bool
    action: str
    hwnd: int
    detail: str


def apply_window_state(action: str, hwnd: int | None = None) -> WindowOpResult:
    """Minimize, maximize, or restore a window deterministically using Win32 ShowWindow."""
    norm = action.strip().lower()
    cmd = _ACTION_TO_CMD.get(norm)
    if cmd is None:
        return WindowOpResult(ok=False, action=norm, hwnd=int(hwnd or 0), detail=f"unsupported_window_action:{norm}")
    if not is_windows():
        return WindowOpResult(ok=False, action=norm, hwnd=int(hwnd or 0), detail="windows_only")

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    target = int(hwnd or user32.GetForegroundWindow())
    if not target:
        return WindowOpResult(ok=False, action=norm, hwnd=0, detail="no_target_window")

    user32.ShowWindow(target, cmd)
    return WindowOpResult(ok=True, action=norm, hwnd=target, detail=f"show_window:{norm}")
