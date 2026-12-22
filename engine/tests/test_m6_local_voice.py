"""Unit and local-server integration tests for 100% offline Option A voice stack."""

from __future__ import annotations

import ctypes
import io
import json
import sys
import threading
import unittest
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine" / "src"))
sys.path.insert(0, str(ROOT / "runtime" / "python_windows"))

from deskpilot_engine.speech import FasterWhisperLocalSTT, LocalSttError, LoopbackWhisperClient
from deskpilot_win.mic_winmm import WAVEFORMATEX, WAVEHDR, encode_wav_pcm16
from deskpilot_win.voice_runner import dedupe_repeated_phrase


class _MockWhisperHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:9999/steal")
            self.end_headers()
            return
        assert b"audio/wav" in body
        assert b"RIFF" in body
        resp = json.dumps({"text": "open notepad"}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp)))
        self.end_headers()
        self.wfile.write(resp)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


class LocalVoiceTests(unittest.TestCase):
    def test_wav_encoder_and_winmm_struct_sizes(self) -> None:
        pcm = b"\x00\x10\x00\xf0" * 100
        wav_bytes = encode_wav_pcm16(pcm, sample_rate=16_000, channels=1)
        self.assertTrue(wav_bytes.startswith(b"RIFF"))
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getframerate(), 16_000)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.readframes(wf.getnframes()), pcm)

        self.assertEqual(ctypes.sizeof(WAVEFORMATEX), 18)
        if sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(WAVEHDR), 48)

    def test_loopback_whisper_client_posts_wav_and_blocks_redirects(self) -> None:
        server = HTTPServer(("127.0.0.1", 0), _MockWhisperHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            wav_bytes = encode_wav_pcm16(b"\x00\x00" * 1600)
            client = LoopbackWhisperClient(endpoint_url=f"http://127.0.0.1:{port}/v1/audio/transcriptions")
            self.assertEqual(client.transcribe_wav(wav_bytes), "open notepad")

            redir_client = LoopbackWhisperClient(endpoint_url=f"http://127.0.0.1:{port}/redirect")
            with self.assertRaises(LocalSttError):
                redir_client.transcribe_wav(wav_bytes)
        finally:
            server.shutdown()
            server.server_close()

    def test_loopback_client_refuses_remote_hosts(self) -> None:
        with self.assertRaises(ValueError):
            LoopbackWhisperClient(endpoint_url="https://api.openai.com/v1/audio/transcriptions")

    def test_faster_whisper_missing_message_is_clear(self) -> None:
        stt = FasterWhisperLocalSTT(model_size="tiny")
        try:
            stt.transcribe_wav(encode_wav_pcm16(b"\x00\x00" * 160))
        except LocalSttError as exc:
            self.assertIn("faster-whisper", str(exc).lower())

    def test_dedupe_repeated_whisper_phrases(self) -> None:
        self.assertEqual(dedupe_repeated_phrase("close notepad, close notepad."), "close notepad")
        self.assertEqual(dedupe_repeated_phrase("open excel, open excel, open excel"), "open excel")
        self.assertEqual(dedupe_repeated_phrase("open chrome and play youtube"), "open chrome and play youtube")


if __name__ == "__main__":
    unittest.main()
