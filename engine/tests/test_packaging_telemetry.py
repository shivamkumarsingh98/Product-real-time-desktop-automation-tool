"""Unit tests for random token vault, privacy-first telemetry, and PII redaction."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine" / "src"))
sys.path.insert(0, str(ROOT / "runtime" / "python_windows"))

from deskpilot_win.privacy_telemetry import (
    build_redacted_last_failure_report,
    build_telemetry_event,
    enqueue_telemetry_event,
    is_telemetry_enabled,
    redact_text,
    set_telemetry_enabled,
)
from deskpilot_win.vault import get_or_create_owner_token


class TestPackagingAndTelemetry(unittest.TestCase):
    def test_owner_token_is_random_and_persistent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            t1 = get_or_create_owner_token(cfg)
            t2 = get_or_create_owner_token(cfg)
            self.assertEqual(t1, t2)
            self.assertGreaterEqual(len(t1), 32)
            self.assertNotIn("1234567890", t1)

            cfg2 = Path(tmp) / "config2.json"
            self.assertNotEqual(t1, get_or_create_owner_token(cfg2))

    def test_redact_text_strips_pii_and_keys(self) -> None:
        raw = (
            r"email user@example.com path C:\Users\shiva\Desktop\secret.xlsx "
            "key gsk_abcdefghijklmnopqrstuvwxyz1234 Bearer eyJhbGciOiJIUzI1NiJ9"
        )
        red = redact_text(raw)
        self.assertNotIn("user@example.com", red)
        self.assertNotIn("shiva", red)
        self.assertNotIn("gsk_abcdefgh", red)
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", red)
        self.assertIn("[EMAIL]", red)
        self.assertIn("[USER]", red)
        self.assertIn("[API_KEY]", red)
        self.assertIn("Bearer [TOKEN]", red)

    def test_telemetry_is_opt_in_and_excludes_transcripts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            q = Path(tmp) / "queue.jsonl"
            self.assertFalse(is_telemetry_enabled(cfg))
            evt = build_telemetry_event(
                status="failed",
                error_code="launch_not_found",
                action_verb="launch",
                app_exe="excel.exe",
                stt_ms=250.0,
                uia_ms=80.0,
                total_ms=330.0,
                implicit_retry=True,
            )
            self.assertFalse(enqueue_telemetry_event(evt, queue_path=q, config_path=cfg))
            self.assertFalse(q.exists())

            set_telemetry_enabled(True, cfg)
            self.assertTrue(enqueue_telemetry_event(evt, queue_path=q, config_path=cfg))
            saved = json.loads(q.read_text(encoding="utf-8").strip())
            self.assertEqual(saved["status"], "failed")
            self.assertNotIn("transcript", saved)
            self.assertNotIn("screenshot", saved)
            self.assertNotIn("window_title", saved)

    def test_redacted_last_failure_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "voice_events.jsonl"
            log.write_text(
                "\n".join(
                    [
                        json.dumps({"ts": 1, "rc": 1, "rms": 0.01, "heard": r"mail me@test.com at C:\Users\shiva\a.txt", "reply": ""}),
                        json.dumps({"ts": 2, "rc": 0, "rms": 0.02, "heard": "open excel", "reply": ""}),
                    ]
                ),
                encoding="utf-8",
            )
            rep = build_redacted_last_failure_report(log)
            self.assertIsNotNone(rep)
            self.assertNotIn("me@test.com", rep["heard_redacted"])  # type: ignore[index]
            self.assertNotIn("shiva", rep["heard_redacted"])  # type: ignore[index]


if __name__ == "__main__":
    unittest.main()
