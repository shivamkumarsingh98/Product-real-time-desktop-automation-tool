"""Double-Escape emergency stop detector (pure logic + Windows key poller)."""

from __future__ import annotations

import ctypes
import time
from dataclasses import dataclass

from .win32_types import VK_ESCAPE, is_windows


@dataclass
class EscapeStopTracker:
    """Triggers emergency stop when two distinct Escape presses occur within `window_s`."""

    window_s: float = 1.0
    _last_press_ts: float | None = None
    _was_down: bool = False

    def feed_edge(self, is_down: bool, monotonic_ts: float | None = None) -> bool:
        """Feed sampled key state; returns True on the rising edge of the second Esc press."""
        now = time.monotonic() if monotonic_ts is None else monotonic_ts
        rising = is_down and not self._was_down
        self._was_down = is_down
        if not rising:
            return False
        if self._last_press_ts is not None and (now - self._last_press_ts) <= self.window_s:
            self._last_press_ts = None
            return True
        self._last_press_ts = now
        return False


def poll_windows_escape_pressed() -> bool:
    """Read live Escape key down state on Windows without installing global hooks."""
    if not is_windows():
        return False
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    return bool(user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000)
