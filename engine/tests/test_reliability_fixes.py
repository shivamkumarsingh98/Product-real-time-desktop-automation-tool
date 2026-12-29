"""Unit tests for process/port reliability, adaptive VAD, Groq error scrubbing, and retry logging."""

from __future__ import annotations

import io
import json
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
from deskpilot_win.app_logging import EVENTS_FILE, LOG_DIR
from deskpilot_win.deskpilot_cli import SingleInstanceLock, pick_free_port, wait_for_port
from deskpilot_win.groq_stt import GroqWhisperSTT
from deskpilot_win.streaming_mic import StreamingSegmenter, StreamingUtteranceConfig, calibrate_ambient_floor
from deskpilot_win.voice_runner import is_retry_command, log_voice_event
from deskpilot_win.window_tracker import WindowInfo, is_self_window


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

    def test_wait_for_port_detects_listening_socket(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]
            self.assertTrue(wait_for_port("127.0.0.1", port, timeout_s=1.0))

    def test_events_file_lives_under_user_log_dir_and_logs_error_code(self) -> None:
        self.assertEqual(EVENTS_FILE.parent, LOG_DIR)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "voice_events.jsonl"
            log_voice_event(
                heard="open test",
                rms=0.0123,
                rc=1,
                error_code="stt_error",
                agent_reply="timeout",
                retry=True,
                events_path=target,
            )
            data = json.loads(target.read_text(encoding="utf-8").strip())
            self.assertEqual(data["error_code"], "stt_error")
            self.assertTrue(data["retry"])
            self.assertEqual(data["rc"], 1)

    def test_calibrate_ambient_floor_scales_with_room_noise(self) -> None:
        quiet_pcm = _pcm16_tone(100)  # ~0.0031 RMS
        noisy_pcm = _pcm16_tone(200)  # ~0.0061 RMS
        with mock.patch("deskpilot_win.streaming_mic.record_pcm16", return_value=quiet_pcm):
            amb_q, thr_q = calibrate_ambient_floor(seconds=0.5)
        with mock.patch("deskpilot_win.streaming_mic.record_pcm16", return_value=noisy_pcm):
            amb_n, thr_n = calibrate_ambient_floor(seconds=0.5)
        self.assertLess(amb_q, amb_n)
        self.assertLess(thr_q, thr_n)
        self.assertGreaterEqual(thr_q, 0.004)

    def test_pilotos_python_window_is_treated_as_self(self) -> None:
        win = WindowInfo(hwnd=123, pid=99999, exe_name="python.exe", title="PilotOS", bounds=(0, 0, 800, 600))
        self.assertTrue(is_self_window(win, self_pid=1))


if __name__ == "__main__":
    unittest.main()
