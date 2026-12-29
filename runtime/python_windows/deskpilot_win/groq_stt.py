"""Fast optional Groq Whisper Large v3 Turbo STT client (zero extra dependencies, stdlib HTTP)."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass

from deskpilot_engine.speech.local_stt import LocalSttError

GROQ_TRANSCRIPTION_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
_KEY_SCRUB_RE = re.compile(r"gsk_[A-Za-z0-9_-]{8,}")


def build_groq_multipart(
    wav_bytes: bytes,
    *,
    model: str = "whisper-large-v3-turbo",
    language: str = "",
) -> tuple[bytes, str]:
    boundary = f"----DeskPilotGroq{uuid.uuid4().hex}"
    parts: list[bytes] = []

    def _field(name: str, value: str) -> None:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8")
        )

    _field("model", model)
    _field("response_format", "json")
    _field("temperature", "0")
    if language and language.lower() != "auto":
        _field("language", language.strip())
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
class GroqWhisperSTT:
    """Calls Groq's fast Whisper Large v3 Turbo endpoint (~0.3s, strong Hindi/English accuracy)."""

    api_key: str = ""
    model: str = "whisper-large-v3-turbo"
    language: str = ""
    timeout_s: float = 15.0

    def transcribe_wav(self, wav_bytes: bytes) -> str:
        key = (self.api_key or os.environ.get("DESKPILOT_API_KEY", "")).strip()
        if not key:
            raise LocalSttError("DESKPILOT_API_KEY is required for groq-whisper backend")
        body, content_type = build_groq_multipart(wav_bytes, model=self.model, language=self.language)
        req = urllib.request.Request(
            GROQ_TRANSCRIPTION_URL,
            data=body,
            headers={
                "Content-Type": content_type,
                "Accept": "application/json",
                "User-Agent": "DeskPilot/0.2",
                "Authorization": f"Bearer {key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                body_txt = exc.read().decode("utf-8", errors="replace").strip()
                detail = _KEY_SCRUB_RE.sub("[REDACTED]", body_txt)[:160]
            except Exception:
                pass
            suffix = f": {detail}" if detail else ""
            raise LocalSttError(f"Groq Whisper returned HTTP {exc.code}{suffix}") from exc
        except Exception as exc:
            raise LocalSttError(f"Groq Whisper request failed: {exc}") from exc
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise LocalSttError("Groq Whisper returned non-JSON response") from exc
        text = data.get("text")
        if not isinstance(text, str):
            raise LocalSttError("Groq Whisper JSON missing 'text' field")
        return text.strip()
