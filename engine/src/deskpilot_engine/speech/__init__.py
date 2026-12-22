"""Speech package exports."""

from .local_stt import FasterWhisperLocalSTT, LocalSttError, LoopbackWhisperClient
from .pipeline import (
    UtteranceAccumulator,
    is_stop_command,
    is_voiced_pcm16,
    pcm16_rms,
    validate_loopback_stt_url,
)

__all__ = [
    "FasterWhisperLocalSTT",
    "LocalSttError",
    "LoopbackWhisperClient",
    "UtteranceAccumulator",
    "is_stop_command",
    "is_voiced_pcm16",
    "pcm16_rms",
    "validate_loopback_stt_url",
]
