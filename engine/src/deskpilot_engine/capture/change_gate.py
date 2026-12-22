"""Zero-dependency perceptual frame-change gate preventing redundant vision calls."""

from __future__ import annotations

from dataclasses import dataclass


def diff_metrics(prev: bytes | None, current: bytes, *, pixel_threshold: int = 16) -> tuple[float, float]:
    """Return (mean_abs_diff, changed_pixel_ratio) on equal-length grayscale thumbnails."""
    if prev is None or len(prev) != len(current) or not current:
        return 255.0, 1.0
    total = 0
    changed_px = 0
    for a, b in zip(prev, current):
        d = abs(a - b)
        total += d
        if d >= pixel_threshold:
            changed_px += 1
    n = len(current)
    return total / n, changed_px / n


def mean_abs_diff(prev: bytes | None, current: bytes) -> float:
    """Compute mean absolute byte difference (0..255) on equal-length grayscale thumbnails."""
    mean_d, _ = diff_metrics(prev, current)
    return mean_d


@dataclass
class FrameChangeGate:
    """Retains a frame when mean diff OR localized changed-area ratio crosses threshold."""

    diff_threshold: float = 1.5
    area_ratio_threshold: float = 0.005  # catches small localized dialog/button changes
    heartbeat_seconds: float = 2.0
    _last_sample: bytes | None = None
    _last_kept_ts: float | None = None

    def should_keep(self, grayscale_thumb: bytes, monotonic_ts: float) -> tuple[bool, bool, float]:
        """Return (keep, is_changed, diff_score)."""
        score, ratio = diff_metrics(self._last_sample, grayscale_thumb)
        changed = score >= self.diff_threshold or ratio >= self.area_ratio_threshold
        heartbeat_due = self._last_kept_ts is None or (monotonic_ts - self._last_kept_ts) >= self.heartbeat_seconds
        keep = changed or heartbeat_due
        if keep:
            self._last_sample = bytes(grayscale_thumb)
            self._last_kept_ts = monotonic_ts
        return keep, changed, round(score, 3)
