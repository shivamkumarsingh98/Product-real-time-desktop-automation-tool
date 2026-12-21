"""Zero-dependency perceptual frame-change gate preventing redundant vision calls."""

from __future__ import annotations

from dataclasses import dataclass


def mean_abs_diff(prev: bytes | None, current: bytes) -> float:
    """Compute mean absolute byte difference (0..255) on equal-length grayscale thumbnails."""
    if prev is None or len(prev) != len(current) or not current:
        return 255.0
    total = sum(abs(a - b) for a, b in zip(prev, current))
    return total / len(current)


@dataclass
class FrameChangeGate:
    """Retains a frame only when visual delta exceeds threshold or heartbeat elapses."""

    diff_threshold: float = 1.5
    heartbeat_seconds: float = 2.0
    _last_sample: bytes | None = None
    _last_kept_ts: float | None = None

    def should_keep(self, grayscale_thumb: bytes, monotonic_ts: float) -> tuple[bool, bool, float]:
        """Return (keep, is_changed, diff_score)."""
        score = mean_abs_diff(self._last_sample, grayscale_thumb)
        changed = score >= self.diff_threshold
        heartbeat_due = self._last_kept_ts is None or (monotonic_ts - self._last_kept_ts) >= self.heartbeat_seconds
        keep = changed or heartbeat_due
        if keep:
            self._last_sample = bytes(grayscale_thumb)
            self._last_kept_ts = monotonic_ts
        return keep, changed, round(score, 3)
