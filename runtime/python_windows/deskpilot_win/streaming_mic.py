"""Streaming silence-endpointed utterance recorder (eliminates fixed 2.5s mid-sentence cuts)."""

from __future__ import annotations

import collections
from dataclasses import dataclass

from deskpilot_engine.speech import is_voiced_pcm16, pcm16_rms

from .mic_winmm import WinmmMicStream, record_pcm16
from .win32_types import is_windows

SAMPLE_RATE = 16_000


@dataclass
class StreamingUtteranceConfig:
    chunk_seconds: float = 0.25
    pre_roll_chunks: int = 2
    end_silence_seconds: float = 0.75
    max_utterance_seconds: float = 8.0
    max_wait_seconds: float = 20.0
    vad_threshold: float = 0.008
    adaptive: bool = True
    noise_floor_multiplier: float = 2.2
    max_adaptive_threshold: float = 0.030


class StreamingSegmenter:
    """Pure state-machine utterance segmenter with adaptive room-noise floor tracking."""

    def __init__(self, config: StreamingUtteranceConfig) -> None:
        self._cfg = config
        self._pre_roll: collections.deque[bytes] = collections.deque(maxlen=max(1, config.pre_roll_chunks))
        self._buf = bytearray()
        self._speaking = False
        self._speech_s = 0.0
        self._silence_s = 0.0
        self.noise_floor: float = max(0.001, config.vad_threshold * 0.5)
        self.last_rms: float = 0.0
        self.max_rms_seen: float = 0.0

    def effective_threshold(self) -> float:
        if not self._cfg.adaptive:
            return self._cfg.vad_threshold
        dyn = self.noise_floor * self._cfg.noise_floor_multiplier
        return min(self._cfg.max_adaptive_threshold, max(self._cfg.vad_threshold, dyn))

    def feed_chunk(self, pcm: bytes) -> bytes | None:
        rms = pcm16_rms(pcm)
        self.last_rms = rms
        if rms > self.max_rms_seen:
            self.max_rms_seen = rms
        thresh = self.effective_threshold()
        voiced = rms >= thresh
        if not self._speaking:
            if self._cfg.adaptive and not voiced:
                self.noise_floor = min(0.020, 0.85 * self.noise_floor + 0.15 * rms)
            self._pre_roll.append(pcm)
            if voiced:
                self._speaking = True
                self._silence_s = 0.0
                self._speech_s = self._cfg.chunk_seconds
                for prev in self._pre_roll:
                    self._buf.extend(prev)
                self._pre_roll.clear()
            return None

        self._buf.extend(pcm)
        self._speech_s += self._cfg.chunk_seconds
        if voiced:
            self._silence_s = 0.0
        else:
            self._silence_s += self._cfg.chunk_seconds

        if self._silence_s >= self._cfg.end_silence_seconds or self._speech_s >= self._cfg.max_utterance_seconds:
            done = bytes(self._buf)
            self._buf.clear()
            self._speaking = False
            self._speech_s = 0.0
            self._silence_s = 0.0
            return done
        return None


def calibrate_ambient_floor(
    *,
    seconds: float = 1.0,
    sample_rate: int = SAMPLE_RATE,
    multiplier: float = 2.2,
    min_threshold: float = 0.004,
    max_threshold: float = 0.025,
) -> tuple[float, float]:
    """Measure ~1s of ambient room noise at startup; returns (ambient_rms, recommended_threshold)."""
    pcm = record_pcm16(seconds, sample_rate=sample_rate)
    ambient = pcm16_rms(pcm) if pcm else 0.0
    threshold = max(min_threshold, min(max_threshold, ambient * multiplier))
    return round(ambient, 4), round(threshold, 4)


def record_utterance_streaming(
    *,
    vad_threshold: float = 0.008,
    max_utterance_seconds: float = 8.0,
    end_silence_seconds: float = 0.75,
    max_wait_seconds: float = 20.0,
    sample_rate: int = SAMPLE_RATE,
    adaptive: bool = True,
    stats_out: dict[str, float] | None = None,
) -> bytes:
    """Record one complete spoken utterance using adaptive silence endpointing (no fixed cutoff)."""
    cfg = StreamingUtteranceConfig(
        chunk_seconds=0.30,
        pre_roll_chunks=2,
        end_silence_seconds=end_silence_seconds,
        max_utterance_seconds=max_utterance_seconds,
        max_wait_seconds=max_wait_seconds,
        vad_threshold=vad_threshold,
        adaptive=adaptive,
    )
    seg = StreamingSegmenter(cfg)
    elapsed = 0.0
    if is_windows():
        try:
            with WinmmMicStream(chunk_seconds=cfg.chunk_seconds, sample_rate=sample_rate) as stream:
                while elapsed < cfg.max_wait_seconds:
                    chunk = stream.read_chunk()
                    if not chunk:
                        elapsed += cfg.chunk_seconds
                        continue
                    elapsed += cfg.chunk_seconds
                    utterance = seg.feed_chunk(chunk)
                    if utterance is not None:
                        if stats_out is not None:
                            stats_out["max_rms"] = seg.max_rms_seen
                            stats_out["noise_floor"] = seg.noise_floor
                            stats_out["threshold"] = seg.effective_threshold()
                        return utterance
            if stats_out is not None:
                stats_out["max_rms"] = seg.max_rms_seen
                stats_out["noise_floor"] = seg.noise_floor
                stats_out["threshold"] = seg.effective_threshold()
            return b""
        except Exception:
            pass
    while elapsed < cfg.max_wait_seconds:
        chunk = record_pcm16(cfg.chunk_seconds, sample_rate=sample_rate)
        elapsed += cfg.chunk_seconds
        utterance = seg.feed_chunk(chunk)
        if utterance is not None:
            if stats_out is not None:
                stats_out["max_rms"] = seg.max_rms_seen
                stats_out["noise_floor"] = seg.noise_floor
                stats_out["threshold"] = seg.effective_threshold()
            return utterance
    if stats_out is not None:
        stats_out["max_rms"] = seg.max_rms_seen
        stats_out["noise_floor"] = seg.noise_floor
        stats_out["threshold"] = seg.effective_threshold()
    return b""
