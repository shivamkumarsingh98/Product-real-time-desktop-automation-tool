"""Unit tests for v0.2.0 UX & safety upgrades: actionable gate, TTS cap, adaptive VAD, report URL, logging."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine" / "src"))
sys.path.insert(0, str(ROOT / "runtime" / "python_windows"))

from deskpilot_engine.router.actionable_gate import is_actionable_command
from deskpilot_win.app_logging import get_app_logger
from deskpilot_win.deskpilot_cli import compute_adaptive_vad_threshold
from deskpilot_win.privacy_telemetry import build_github_issue_url
from deskpilot_win.voice_runner import cap_tts_words, parse_yes_no_voice


class TestV020UxAndSafety(unittest.TestCase):
    def test_actionable_gate_filters_chatter(self) -> None:
        self.assertTrue(is_actionable_command("open excel"))
        self.assertTrue(is_actionable_command("take photo"))
        self.assertTrue(is_actionable_command("2 plus 2"))
        self.assertTrue(is_actionable_command("don't save"))
        self.assertFalse(is_actionable_command("Good afternoon."))
        self.assertFalse(is_actionable_command("What would you've learned from the audience?"))
        self.assertFalse(is_actionable_command("I know of you who are interested in this."))

    def test_tts_word_cap(self) -> None:
        long_text = " ".join(f"word{i}" for i in range(40))
        capped = cap_tts_words(long_text, max_words=20)
        self.assertTrue(capped.endswith("..."))
        self.assertEqual(len(capped.split()), 20)
        self.assertEqual(cap_tts_words("Done.", max_words=20), "Done.")

    def test_adaptive_vad_threshold(self) -> None:
        quiet_mic = compute_adaptive_vad_threshold(0.002, 0.008)
        self.assertGreaterEqual(quiet_mic, 0.004)
        self.assertLess(quiet_mic, 0.008)

        loud_mic = compute_adaptive_vad_threshold(0.005, 0.05)
        self.assertGreater(loud_mic, 0.010)
        self.assertLessEqual(loud_mic, 0.025)

    def test_github_issue_url_omits_transcript(self) -> None:
        url = build_github_issue_url(
            {"rc": 1, "rms": 0.02, "heard_redacted": "secret email shivam@test.com", "reply_redacted": "secret"}
        )
        self.assertTrue(url.startswith("https://github.com/shivamkumarsingh98/Product-real-time-desktop-automation-tool/issues/new?"))
        self.assertNotIn("shivam%40test.com", url)
        self.assertNotIn("secret", url)

    def test_rotating_logger_writes_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "app.log"
            log = get_app_logger("deskpilot_test_logger", log_path=p)
            log.info("hello_v020")
            self.assertTrue(p.exists())
            self.assertIn("hello_v020", p.read_text(encoding="utf-8"))
            for h in list(log.handlers):
                h.close()
                log.removeHandler(h)

    def test_voice_yes_no_confirmation_parser(self) -> None:
        self.assertTrue(parse_yes_no_voice("yes"))
        self.assertTrue(parse_yes_no_voice("Yes, please."))
        self.assertTrue(parse_yes_no_voice("haan"))
        self.assertTrue(parse_yes_no_voice("okay"))
        self.assertFalse(parse_yes_no_voice("no"))
        self.assertFalse(parse_yes_no_voice("no, yes"))
        self.assertFalse(parse_yes_no_voice("nahi"))
        self.assertFalse(parse_yes_no_voice(""))
        self.assertFalse(parse_yes_no_voice("maybe later"))

    def test_youtube_video_id_extractor_and_groq_multipart(self) -> None:
        from deskpilot_win.groq_stt import build_groq_multipart
        from deskpilot_win.tools.youtube_resolver import extract_first_video_id

        html = 'var yt = {"videoId":"AETFvQonfV8","title":"Hanuman Chalisa"};'
        self.assertEqual(extract_first_video_id(html), "AETFvQonfV8")
        self.assertIsNone(extract_first_video_id("<html>no videos</html>"))

        body, ct = build_groq_multipart(b"RIFFWAVE", model="whisper-large-v3-turbo", language="en")
        self.assertIn("multipart/form-data; boundary=", ct)
        self.assertIn(b"whisper-large-v3-turbo", body)
        self.assertIn(b"RIFFWAVE", body)

    def test_dashboard_mask_api_key(self) -> None:
        from deskpilot_win.dashboard_ui import mask_api_key

        self.assertEqual(mask_api_key(""), "Not configured")
        self.assertEqual(mask_api_key("short"), "••••••••")
        self.assertEqual(mask_api_key("gsk_1234567890abcd"), "gsk_••••••••abcd")


if __name__ == "__main__":
    unittest.main()
