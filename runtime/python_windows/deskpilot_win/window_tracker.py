"""Active window tracker that excludes DeskPilot's own PID/windows to prevent self-targeting."""

from __future__ import annotations

import os
from dataclasses import dataclass

from .process_identity import WindowInfo, list_visible_windows

_SELF_TITLES = frozenset(
    {
        "deskpilot",
        "deskpilot confirmation",
        "deskpilot pill",
        "pilotos",
        "pilotos desktop",
        "pilotos confirmation",
        "pilotos pill",
    }
)


@dataclass(frozen=True)
class TrackedWindow:
    hwnd: int
    pid: int
    exe_name: str
    title: str
    bounds: tuple[int, int, int, int]


def is_self_window(win: WindowInfo, *, self_pid: int | None = None) -> bool:
    """Return True if the window belongs to DeskPilot/PilotOS itself (overlay pill, GUI, or own process)."""
    pid = os.getpid() if self_pid is None else self_pid
    if win.pid == pid:
        return True
    low_title = win.title.strip().lower()
    if low_title in _SELF_TITLES or low_title.startswith("pilotos ") or low_title.startswith("deskpilot "):
        return True
    if win.exe_name.strip().lower() in {"deskpilot.exe", "deskpilot-gui.exe"}:
        return True
    return False


def pick_target_window(
    windows: list[WindowInfo],
    *,
    self_pid: int | None = None,
    ignore_exes: frozenset[str] = frozenset(),
) -> TrackedWindow | None:
    """Pick the topmost visible window that is NOT DeskPilot itself and NOT in ignore_exes."""
    for win in windows:
        if is_self_window(win, self_pid=self_pid):
            continue
        if win.exe_name.strip().lower() in ignore_exes:
            continue
        bx, by, bw, bh = win.bounds
        if bw < 50 or bh < 50:
            continue
        return TrackedWindow(hwnd=win.hwnd, pid=win.pid, exe_name=win.exe_name, title=win.title, bounds=win.bounds)
    return None


class ActiveWindowTracker:
    """Remembers the most recent non-self user application window across voice turns."""

    def __init__(self, *, ignore_consoles: bool = False) -> None:
        self._last: TrackedWindow | None = None
        self._ignore_exes = (
            frozenset({"windowsterminal.exe", "powershell.exe", "cmd.exe", "conhost.exe"})
            if ignore_consoles
            else frozenset()
        )

    def refresh(self) -> TrackedWindow | None:
        wins = list_visible_windows(include_minimized=False)
        picked = pick_target_window(wins, ignore_exes=self._ignore_exes)
        if picked is not None:
            self._last = picked
        return self._last

    @property
    def last(self) -> TrackedWindow | None:
        return self._last

    def format_summary(self) -> str:
        cur = self._last
        if cur is None:
            return "active_window: unknown"
        short_title = cur.title.strip().replace("\n", " ")[:60]
        return f"active_window: {cur.exe_name} ({short_title})"
