"""Unit tests for process/port reliability, adaptive VAD, Groq error scrubbing, and retry logging."""

from __future__ import annotations

import io
import socket
import struct
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "runtime" / "python_windows"))
sys.path.insert(0, str(ROOT / "engine" / "src"))

from deskpilot_engine.speech.local_stt import LocalSttError
from deskpilot_win.deskpilot_cli import SingleInstanceLock, pick_free_port
from deskpilot_win.groq_stt import GroqWhisperSTT
from deskpilot_win.streaming_mic import StreamingSegmenter, StreamingUtteranceConfig
from deskpilot_win.voice_runner import is_retry_command


def _pcm16_tone(amp: int, samples: int = 1600) -> bytes:
    return struct.pack(f"<{samples}h", *([amp] * samples))


class ReliabilityFixTests(unittest.TestCase):
    def test_pick_free_port_falls_back_when_preferred_is_busy(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
            blocker.bind(("127.0.0.1", 0))
            blocker.listen(1)
            busy_port = blocker.getsockname()[1]
            assigned = pick_free_port("127.0.0.1", preferred=busy_port)
            self.assertNotEqual(assigned, busy_port)
            self.assertGreater(assigned, 0)

    def test_single_instance_lock_blocks_second_acquire(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "deskpilot.lock"
            first = SingleInstanceLock(lock_path)
            second = SingleInstanceLock(lock_path)
            self.assertTrue(first.acquire())
            try:
                self.assertFalse(second.acquire())
            finally:
                first.release()
            self.assertTrue(second.acquire())
            second.release()

    def test_adaptive_vad_tracks_noise_floor_and_captures_speech(self) -> None:
        cfg = StreamingUtteranceConfig(
            chunk_seconds=0.3,
            pre_roll_chunks=2,
            end_silence_seconds=0.6,
            vad_threshold=0.004,
            adaptive=True,
            noise_floor_multiplier=2.2,
        )
        seg = StreamingSegmenter(cfg)
        ambient = _pcm16_tone(120)  # ~0.0037 RMS (quiet room noise below floor)
        for _ in range(5):
            self.assertIsNone(seg.feed_chunk(ambient))
        self.assertGreater(seg.effective_threshold(), 0.004)
        # Clear speech well above ambient triggers and endpoints cleanly.
        speech = _pcm16_tone(2500)
        self.assertIsNone(seg.feed_chunk(speech))
        self.assertIsNone(seg.feed_chunk(ambient))
        done = seg.feed_chunk(ambient)
        self.assertIsNotNone(done)
        assert done is not None
        self.assertGreater(len(done), 0)

    def test_is_retry_command_detects_overlap_and_respects_window(self) -> None:
        self.assertTrue(is_retry_command("Open.", 10.0, "Open browser play YouTube.", 17.0))
        self.assertTrue(is_retry_command("Blank workbook.", 10.0, "And workbook.", 16.0))
        self.assertFalse(is_retry_command("Open.", 10.0, "Open Excel.", 25.0))
        self.assertFalse(is_retry_command("Open camera.", 10.0, "Take photo.", 12.0))

    def test_groq_http_error_includes_redacted_detail(self) -> None:
        raw_body = b'{"error":{"message":"Invalid key gsk_SECRET1234567890"}}'
        http_err = urllib.error.HTTPError(
            url="https://api.groq.com/openai/v1/audio/transcriptions",
            code=401,
            msg="Unauthorized",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(raw_body),
        )
        stt = GroqWhisperSTT(api_key="gsk_dummykey")
        try:
            with mock.patch("urllib.request.urlopen", side_effect=http_err):
                with self.assertRaises(LocalSttError) as ctx:
                    stt.transcribe_wav(b"RIFFdemo")
        finally:
            http_err.close()
        msg = str(ctx.exception)
        self.assertIn("HTTP 401", msg)
        self.assertIn("[REDACTED]", msg)
        self.assertNotIn("SECRET1234567890", msg)


if __name__ == "__main__":
    unittest.main()
