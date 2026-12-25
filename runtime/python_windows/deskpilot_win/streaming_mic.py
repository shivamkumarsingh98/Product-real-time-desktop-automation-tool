"""Streaming silence-endpointed utterance recorder (eliminates fixed 2.5s mid-sentence cuts)."""

from __future__ import annotations

import collections
from dataclasses import dataclass

from deskpilot_engine.speech import is_voiced_pcm16

from .mic_winmm import record_pcm16

SAMPLE_RATE = 16_000


@dataclass
class StreamingUtteranceConfig:
    chunk_seconds: float = 0.25
    pre_roll_chunks: int = 2
    end_silence_seconds: float = 0.75
    max_utterance_seconds: float = 8.0
    max_wait_seconds: float = 20.0
    vad_threshold: float = 0.008


class StreamingSegmenter:
    """Pure state-machine utterance segmenter (easy to unit test without a microphone)."""

    def __init__(self, config: StreamingUtteranceConfig) -> None:
        self._cfg = config
        self._pre_roll: collections.deque[bytes] = collections.deque(maxlen=max(1, config.pre_roll_chunks))
        self._buf = bytearray()
        self._speaking = False
        self._speech_s = 0.0
        self._silence_s = 0.0

    def feed_chunk(self, pcm: bytes) -> bytes | None:
        voiced = is_voiced_pcm16(pcm, threshold=self._cfg.vad_threshold)
        if not self._speaking:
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


def record_utterance_streaming(
    *,
    vad_threshold: float = 0.008,
    max_utterance_seconds: float = 8.0,
    end_silence_seconds: float = 0.75,
    max_wait_seconds: float = 20.0,
    sample_rate: int = SAMPLE_RATE,
) -> bytes:
    """Record one complete spoken utterance using chunked silence endpointing (no fixed cutoff)."""
    cfg = StreamingUtteranceConfig(
        chunk_seconds=0.30,
        pre_roll_chunks=2,
        end_silence_seconds=end_silence_seconds,
        max_utterance_seconds=max_utterance_seconds,
        max_wait_seconds=max_wait_seconds,
        vad_threshold=vad_threshold,
    )
    seg = StreamingSegmenter(cfg)
    elapsed = 0.0
    while elapsed < cfg.max_wait_seconds:
        chunk = record_pcm16(cfg.chunk_seconds, sample_rate=sample_rate)
        elapsed += cfg.chunk_seconds
        utterance = seg.feed_chunk(chunk)
        if utterance is not None:
            return utterance
    return b""
