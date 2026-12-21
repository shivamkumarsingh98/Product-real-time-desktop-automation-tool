"""Unit tests for M6 Speech, M8 Consent/Overlay, and M9 App Profiles/MCP Gateway."""

from __future__ import annotations

import array
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine" / "src"))
sys.path.insert(0, str(ROOT / "apps" / "windows"))

from deskpilot_engine.app_profiles import MAX_APPS, MAX_NOTES_PER_APP, AppProfileStore
from deskpilot_engine.config import ExecutionMode, Platform
from deskpilot_engine.mcp_gateway import McpGateway, verify_bearer_token
from deskpilot_engine.session.consent import ConsentLedger
from deskpilot_engine.speech import (
    UtteranceAccumulator,
    is_stop_command,
    is_voiced_pcm16,
    validate_loopback_stt_url,
)
from overlay_ui import AnnotationRect, CompanionState, OverlayStateModel


def _tone_pcm16(amplitude: int, samples: int = 1600) -> bytes:
    arr = array.array("h", [amplitude if i % 2 == 0 else -amplitude for i in range(samples)])
    return arr.tobytes()


class SpeechPipelineTests(unittest.TestCase):
    def test_vad_utterance_and_stop_phrases(self) -> None:
        loud = _tone_pcm16(4000, samples=3200)  # 0.2s @ 16kHz
        quiet = _tone_pcm16(0, samples=6400)  # 0.4s @ 16kHz
        self.assertTrue(is_voiced_pcm16(loud))
        self.assertFalse(is_voiced_pcm16(quiet))

        acc = UtteranceAccumulator(sample_rate=16_000, end_silence_s=0.6)
        self.assertIsNone(acc.feed(quiet))  # leading silence ignored
        self.assertIsNone(acc.feed(loud))
        self.assertIsNone(acc.feed(quiet))  # 0.4s silence < 0.6s
        done = acc.feed(quiet)  # 0.8s silence -> complete utterance
        self.assertIsNotNone(done)

        self.assertTrue(is_stop_command("Stop!"))
        self.assertTrue(is_stop_command("ruk jao."))
        self.assertTrue(is_stop_command("band karo"))
        self.assertFalse(is_stop_command("please stop the video and scroll"))

    def test_loopback_stt_guard(self) -> None:
        self.assertEqual(
            validate_loopback_stt_url("http://127.0.0.1:8178/v1/audio/transcriptions"),
            "http://127.0.0.1:8178/v1/audio/transcriptions",
        )
        for bad in (
            "https://api.openai.com/v1/audio/transcriptions",
            "http://evil.example.com:8178/v1",
            "http://user:pass@127.0.0.1:8178/v1",
            "ftp://127.0.0.1:8178/v1",
        ):
            with self.assertRaises(ValueError):
                validate_loopback_stt_url(bad)


class AppProfileAndMcpTests(unittest.TestCase):
    def test_app_profile_scoping_and_limits(self) -> None:
        store = AppProfileStore()
        store.add_note("Outlook.exe", "Sign with Best regards")
        self.assertIn("Best regards", store.fenced_hint_for("outlook"))
        self.assertEqual(store.fenced_hint_for("notepad.exe"), "")
        self.assertIn("[[UNTRUSTED:app_profile]]", store.fenced_hint_for("Outlook"))

        for i in range(MAX_NOTES_PER_APP - 1):
            store.add_note("outlook", f"note {i}")
        with self.assertRaises(ValueError):
            store.add_note("outlook", "overflow")

        for i in range(MAX_APPS - 1):
            store.add_note(f"app{i}", "hello")
        with self.assertRaises(ValueError):
            store.add_note("one_too_many", "hello")

    def test_mcp_gateway_safety_egress_and_auth(self) -> None:
        self.assertTrue(verify_bearer_token("secret-token-123", "Bearer secret-token-123"))
        self.assertFalse(verify_bearer_token("secret-token-123", "Bearer wrong"))
        self.assertFalse(verify_bearer_token("secret-token-123", None))

        gw = McpGateway(platform=Platform.WINDOWS, mode=ExecutionMode.SIMULATE, allowed_providers=("ollama",))
        self.assertTrue(gw.handle_call("deskpilot_observe", {})["ok"])

        # Coach mode blocks acting commands identically to direct sessions.
        gw.handle_call("deskpilot_set_mode", {"mode": "coach"})
        res_coach = gw.handle_call("deskpilot_act", {"line": "pointer_tap 10 20"})
        self.assertFalse(res_coach["ok"])
        self.assertEqual(res_coach["decision"], "block")

        # Cannot switch mode while busy.
        gw.busy = True
        self.assertFalse(gw.handle_call("deskpilot_set_mode", {"mode": "silent"})["ok"])
        gw.busy = False
        self.assertTrue(gw.handle_call("deskpilot_set_mode", {"mode": "silent"})["ok"])

        # Egress allowlist enforced on MCP task submissions.
        denied = gw.handle_call("deskpilot_run_task", {"text": "open mail", "provider": "openai:gpt-test"})
        self.assertFalse(denied["ok"])
        allowed = gw.handle_call("deskpilot_run_task", {"text": "open mail", "provider": "ollama:local"})
        self.assertTrue(allowed["ok"])

        gw.handle_call("deskpilot_stop", {})
        self.assertTrue(gw.stopped)


class ConsentAndOverlayTests(unittest.TestCase):
    def test_consent_persistence_and_new_vendor_reprompt(self) -> None:
        ledger = ConsentLedger()
        self.assertEqual(ledger.missing_approvals(["openai:a", "gemini:b"]), ["gemini:b", "openai:a"])
        ledger.accept(["openai:a"])
        self.assertTrue(ledger.is_cleared(["openai:a"]))
        self.assertFalse(ledger.is_cleared(["openai:a", "anthropic:c"]))
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "consent.json"
            ledger.save(p)
            loaded = ConsentLedger.load(p)
            self.assertTrue(loaded.is_cleared(["openai:a"]))
            loaded.revoke_all()
            self.assertFalse(loaded.is_cleared(["openai:a"]))

    def test_overlay_blocks_drawing_over_password_fields(self) -> None:
        ov = OverlayStateModel()
        secure_boxes = [(100, 100, 200, 40)]
        self.assertFalse(
            ov.add_annotation(AnnotationRect("box", 120, 110, 50, 20, "pw"), secure_regions=secure_boxes)
        )
        self.assertTrue(
            ov.add_annotation(AnnotationRect("ring", 10, 10, 60, 40, "Search"), secure_regions=secure_boxes)
        )
        self.assertEqual(len(ov.annotations), 1)
        ov.show_approval("tap @4", timeout_s=30)
        self.assertEqual(ov.state, CompanionState.PAUSED)
        ov.clear_approval()
        ov.clear_annotations()
        self.assertEqual(ov.annotations, [])


if __name__ == "__main__":
    unittest.main()
