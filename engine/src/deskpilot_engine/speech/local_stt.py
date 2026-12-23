"""100% offline local Speech-to-Text adapters (loopback whisper.cpp + local faster-whisper)."""

from __future__ import annotations

import io
import json
import os
import urllib.error
import urllib.request
import uuid
import wave
from dataclasses import dataclass

from .pipeline import validate_loopback_stt_url


class LocalSttError(RuntimeError):
    """Raised when local offline transcription fails or refuses unsafe egress."""


class _BlockRedirects(urllib.request.HTTPRedirectHandler):
    """Never follow HTTP redirects from a local STT server."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        raise LocalSttError(f"local STT refused HTTP redirect ({code})")


def _build_multipart_wav(wav_bytes: bytes, *, language: str = "", model: str = "whisper-1") -> tuple[bytes, str]:
    boundary = f"----DeskPilotBoundary{uuid.uuid4().hex}"
    parts: list[bytes] = []

    def _add_field(name: str, value: str) -> None:
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode("utf-8")
        )

    _add_field("model", model)
    _add_field("response_format", "json")
    if language and language.lower() != "auto":
        _add_field("language", language.strip())

    parts.append(
        (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="speech.wav"\r\n'
            "Content-Type: audio/wav\r\n\r\n"
        ).encode("utf-8")
        + wav_bytes
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


@dataclass
class LoopbackWhisperClient:
    """Posts WAV audio strictly to a loopback whisper.cpp server (no proxies, no redirects, no keys)."""

    endpoint_url: str = "http://127.0.0.1:8178/v1/audio/transcriptions"
    language: str = ""
    timeout_s: float = 30.0

    def __post_init__(self) -> None:
        self.endpoint_url = validate_loopback_stt_url(self.endpoint_url)

    def transcribe_wav(self, wav_bytes: bytes) -> str:
        # Re-validate defensively before every call.
        url = validate_loopback_stt_url(self.endpoint_url)
        body, content_type = _build_multipart_wav(wav_bytes, language=self.language)
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": content_type, "Accept": "application/json"},
            method="POST",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _BlockRedirects())
        try:
            with opener.open(req, timeout=self.timeout_s) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except LocalSttError:
            raise
        except urllib.error.HTTPError as exc:
            raise LocalSttError(f"local STT returned HTTP {exc.code}") from exc
        except Exception as exc:
            raise LocalSttError(f"cannot reach local whisper server at {url}: {exc}") from exc

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise LocalSttError("local STT returned non-JSON response") from exc
        text = data.get("text")
        if not isinstance(text, str):
            raise LocalSttError("local STT JSON missing 'text' field")
        return text.strip()


@dataclass
class FasterWhisperLocalSTT:
    """Runs faster-whisper locally on CPU/GPU without sending audio anywhere."""

    model_size: str = "base"
    device: str = "cpu"
    compute_type: str = "int8"
    language: str | None = None
    initial_prompt: str = "Desktop voice command."
    beam_size: int = 1
    compression_ratio_threshold: float = 2.2
    no_repeat_ngram_size: int = 3
    repetition_penalty: float = 1.1
    _model: object | None = None

    def _ensure_model(self) -> object:
        if self._model is not None:
            return self._model
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        try:
            from faster_whisper import WhisperModel  # type: ignore[import-not-found]
        except ImportError as exc:
            raise LocalSttError(
                "faster-whisper is not installed yet. Install it in a Python 3.12 venv "
                "or start a local whisper.cpp server at http://127.0.0.1:8178/v1/audio/transcriptions"
            ) from exc
        threads = min(8, max(2, os.cpu_count() or 4))
        self._model = WhisperModel(
            self.model_size,
            device=self.device,
            compute_type=self.compute_type,
            cpu_threads=threads,
        )
        return self._model

    def transcribe_wav(self, wav_bytes: bytes) -> str:
        """Decode PCM16 WAV into float32 numpy array directly (bypasses PyAV/ffmpeg entirely)."""
        text, _lp, _ns = self.transcribe_wav_detailed(wav_bytes)
        return text

    def transcribe_wav_detailed(self, wav_bytes: bytes) -> tuple[str, float, float]:
        """Return (text, avg_logprob, no_speech_prob) for confidence gating."""
        model = self._ensure_model()
        try:
            import numpy as np  # type: ignore[import-not-found]
        except ImportError as exc:
            raise LocalSttError("numpy is required for local faster-whisper decoding") from exc

        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            if wf.getsampwidth() != 2:
                raise LocalSttError("expected 16-bit PCM WAV input")
            channels = wf.getnchannels()
            sample_rate = wf.getframerate()
            raw_pcm = wf.readframes(wf.getnframes())

        samples = np.frombuffer(raw_pcm, dtype=np.int16).astype(np.float32) / 32768.0
        if channels > 1:
            samples = samples.reshape(-1, channels).mean(axis=1)
        if sample_rate != 16_000 and len(samples) > 0:
            # Simple linear resample to Whisper's 16 kHz input rate.
            target_len = max(1, int(round(len(samples) * 16_000 / sample_rate)))
            x_old = np.linspace(0.0, 1.0, num=len(samples), endpoint=False)
            x_new = np.linspace(0.0, 1.0, num=target_len, endpoint=False)
            samples = np.interp(x_new, x_old, samples).astype(np.float32)

        segments, _info = model.transcribe(  # type: ignore[attr-defined]
            samples,
            language=self.language if self.language and self.language != "auto" else None,
            initial_prompt=self.initial_prompt or None,
            beam_size=self.beam_size,
            best_of=1,
            temperature=0.0,
            compression_ratio_threshold=self.compression_ratio_threshold,
            no_repeat_ngram_size=self.no_repeat_ngram_size,
            repetition_penalty=self.repetition_penalty,
            vad_filter=True,
            condition_on_previous_text=False,
            no_speech_threshold=0.6,
        )
        segs = list(segments)
        text = " ".join(seg.text.strip() for seg in segs if seg.text.strip()).strip()
        if not segs:
            return text, -5.0, 1.0
        avg_lp = sum(float(getattr(s, "avg_logprob", 0.0)) for s in segs) / len(segs)
        max_ns = max(float(getattr(s, "no_speech_prob", 0.0)) for s in segs)
        return text, avg_lp, max_ns
