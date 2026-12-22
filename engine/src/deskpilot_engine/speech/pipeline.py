"""Clean-room voice pipeline helpers: VAD, stop-phrase detection, and loopback-only STT guard."""

from __future__ import annotations

import array
import math
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from ..policy import is_loopback_host

_STOP_PHRASES = frozenset(
    {
        "stop",
        "stop it",
        "stop now",
        "stop listening",
        "quit assistant",
        "exit assistant",
        "abort",
        "halt",
        "never mind",
        "ruk jao",
        "ruko",
        "band karo",
    }
)
_PUNCT_RE = re.compile(r"[.!?,;:]+")


def pcm16_rms(pcm: bytes) -> float:
    """Compute normalized RMS energy (0.0..1.0) for signed 16-bit LE mono PCM."""
    usable = len(pcm) // 2 * 2
    if usable == 0:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm[:usable])
    if not samples:
        return 0.0
    mean_sq = sum(s * s for s in samples) / len(samples)
    return math.sqrt(mean_sq) / 32768.0


def is_voiced_pcm16(pcm: bytes, threshold: float = 0.015) -> bool:
    return pcm16_rms(pcm) >= threshold


def is_stop_command(transcript: str) -> bool:
    """Detect direct spoken stop/cancel phrases (English + common Hinglish)."""
    cleaned = _PUNCT_RE.sub("", transcript.strip().lower()).strip()
    return cleaned in _STOP_PHRASES


def validate_loopback_stt_url(url: str) -> str:
    """Strictly allow only literal loopback HTTP endpoints for local-voice privacy."""
    parsed = urlsplit(url.strip())
    if parsed.scheme != "http":
        raise ValueError("local STT endpoint must use http:// on loopback")
    if parsed.username or parsed.password:
        raise ValueError("local STT endpoint must not embed credentials")
    if not is_loopback_host(parsed.hostname):
        raise ValueError(f"local STT refuses non-loopback host '{parsed.hostname}'")
    return url.strip()


@dataclass
class UtteranceAccumulator:
    """Segments PCM16 audio into complete utterances using silence endpointing."""

    sample_rate: int = 16_000
    rms_threshold: float = 0.015
    end_silence_s: float = 0.6
    max_utterance_s: float = 20.0

    def __post_init__(self) -> None:
        self._buf = bytearray()
        self._in_speech = False
        self._silence_bytes = 0

    def _bytes_per_sec(self) -> int:
        return self.sample_rate * 2

    def feed(self, pcm: bytes) -> bytes | None:
        """Append one audio chunk; returns completed utterance bytes when endpointed."""
        voiced = is_voiced_pcm16(pcm, threshold=self.rms_threshold)
        if voiced:
            self._in_speech = True
            self._silence_bytes = 0
            self._buf.extend(pcm)
        elif self._in_speech:
            self._buf.extend(pcm)
            self._silence_bytes += len(pcm)
        else:
            return None

        max_bytes = int(self.max_utterance_s * self._bytes_per_sec())
        silence_limit = int(self.end_silence_s * self._bytes_per_sec())
        if len(self._buf) >= max_bytes or self._silence_bytes >= silence_limit:
            done = bytes(self._buf)
            self.reset()
            return done
        return None

    def reset(self) -> None:
        self._buf.clear()
        self._in_speech = False
        self._silence_bytes = 0
