"""Clean-room full-duplex Live Session coordinator with barge-in and AX-first resolution."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from ..speech import is_stop_command, is_voiced_pcm16
from ..verifier import FastVerifier, OfflineHeuristicVerifier


@dataclass(frozen=True)
class LiveToolResult:
    tool: str
    ok: bool
    detail: str
    resolved_ref: str | None = None


@dataclass
class LiveSessionCoordinator:
    """Handles continuous audio, <=1 fps frames, semantic tools, and instant barge-in."""

    local_voice_only: bool = False
    max_fps: float = 1.0
    verifier: FastVerifier = field(default_factory=OfflineHeuristicVerifier)
    assistant_speaking: bool = False
    halted_by_stop: bool = False
    barge_in_count: int = 0
    _last_frame_ts: float = 0.0
    _refs: dict[str, dict[str, Any]] = field(default_factory=dict)
    _queued_actions: list[str] = field(default_factory=list)

    def ensure_allowed(self) -> None:
        if self.local_voice_only:
            raise PermissionError("Live Session is disabled while local-only voice privacy is active")

    def should_send_frame(self, monotonic_ts: float | None = None) -> bool:
        self.ensure_allowed()
        now = time.monotonic() if monotonic_ts is None else monotonic_ts
        min_gap = 1.0 / max(0.1, self.max_fps)
        if (now - self._last_frame_ts) >= min_gap:
            self._last_frame_ts = now
            return True
        return False

    def ingest_mic_pcm(self, pcm: bytes) -> bool:
        """Process incoming mic PCM; returns True if barge-in stopped assistant output."""
        self.ensure_allowed()
        if self.assistant_speaking and is_voiced_pcm16(pcm):
            self.assistant_speaking = False
            self._queued_actions.clear()
            self.barge_in_count += 1
            return True
        return False

    def ingest_transcript(self, text: str) -> bool:
        """Handle spoken transcript; returns True when a stop phrase halts pending actions."""
        if is_stop_command(text):
            self.assistant_speaking = False
            self._queued_actions.clear()
            self.halted_by_stop = True
            return True
        self.halted_by_stop = False
        return False

    def tool_find(self, description: str, elements: list[dict[str, Any]]) -> LiveToolResult:
        """Accessibility-first element resolution (secure/password elements strictly skipped)."""
        needle = description.strip().lower()
        if not needle:
            return LiveToolResult("find", False, "empty target description")
        matches = [
            el
            for el in elements
            if not el.get("is_password")
            and el.get("enabled", True) is True
            and needle in str(el.get("name", "")).lower()
        ]
        if not matches:
            return LiveToolResult("find", False, f"no accessible element matched '{description}'")
        ref = f"t{len(self._refs) + 1}"
        self._refs[ref] = matches[0]
        return LiveToolResult("find", True, f"resolved '{matches[0].get('name', '')}'", resolved_ref=ref)

    def tool_check(self, question: str, observation_text: str) -> LiveToolResult:
        res = self.verifier.goal_reached(question, observation_text)
        return LiveToolResult("check", True, f"probability={res.probability:.2f}")

    def tool_act_ref(self, ref: str, action: str) -> LiveToolResult:
        if self.halted_by_stop:
            return LiveToolResult("act", False, "halted by user stop phrase")
        target = self._refs.get(ref)
        if target is None:
            return LiveToolResult("act", False, f"unknown find ref '{ref}'")
        if target.get("is_password"):
            return LiveToolResult("act", False, "secure password field refused")
        cmd = f"{action} @{target['id']}"
        self._queued_actions.append(cmd)
        return LiveToolResult("act", True, cmd, resolved_ref=ref)
