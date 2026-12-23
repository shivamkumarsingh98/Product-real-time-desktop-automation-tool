"""Structured multi-turn conversation state (prevents prompt-injection from string concatenation)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass(frozen=True)
class TurnRecord:
    role: str  # "user" | "assistant"
    text: str
    ts: float


@dataclass
class ConversationState:
    """Tracks bounded structured follow-up turns separately from raw user goals."""

    max_turns: int = 8
    question_ttl_s: float = 60.0
    pending_question: str = ""
    pending_question_ts: float = 0.0
    history: list[TurnRecord] = field(default_factory=list)

    def record_user(self, text: str, *, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        cleaned = text.strip()[:400]
        if not cleaned:
            return
        self.history.append(TurnRecord(role="user", text=cleaned, ts=ts))
        self._trim()

    def record_assistant(self, text: str, *, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        cleaned = text.strip()[:400]
        if not cleaned:
            return
        self.history.append(TurnRecord(role="assistant", text=cleaned, ts=ts))
        if cleaned.endswith("?"):
            self.pending_question = cleaned
            self.pending_question_ts = ts
        self._trim()

    def clear_pending_question(self) -> None:
        self.pending_question = ""
        self.pending_question_ts = 0.0

    def active_question(self, *, now: float | None = None) -> str:
        if not self.pending_question:
            return ""
        ts = time.monotonic() if now is None else now
        if (ts - self.pending_question_ts) > self.question_ttl_s:
            self.clear_pending_question()
            return ""
        return self.pending_question

    def render_notes(self, *, now: float | None = None) -> str:
        """Format bounded untrusted history lines for `fence_untrusted('history', ...)`."""
        lines: list[str] = []
        q = self.active_question(now=now)
        if q:
            lines.append(f"pending_question: {q}")
        for rec in self.history[-self.max_turns :]:
            lines.append(f"{rec.role}: {rec.text}")
        return "\n".join(lines)

    def _trim(self) -> None:
        if len(self.history) > self.max_turns:
            self.history = self.history[-self.max_turns :]
