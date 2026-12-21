"""Unit tests for M7 Live Session, M10 Org Policy & Audit Logger, and M11 Signed Updates."""

from __future__ import annotations

import array
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine" / "src"))

from deskpilot_engine.config import ExecutionMode
from deskpilot_engine.live import LiveSessionCoordinator
from deskpilot_engine.policy import EgressDeniedError, OrgPolicy
from deskpilot_engine.telemetry import AuditLogger, verify_audit_chain
from deskpilot_engine.updates import UpdateValidationError, verify_artifact_sha256, verify_manifest


def _voiced_pcm() -> bytes:
    return array.array("h", [5000 if i % 2 == 0 else -5000 for i in range(1600)]).tobytes()


class LiveSessionTests(unittest.TestCase):
    def test_barge_in_stop_phrase_and_local_voice_lock(self) -> None:
        live = LiveSessionCoordinator(max_fps=1.0)
        self.assertTrue(live.should_send_frame(10.0))
        self.assertFalse(live.should_send_frame(10.4))
        self.assertTrue(live.should_send_frame(11.1))

        els = [
            {"id": 1, "role": "button", "name": "Send Email", "enabled": True},
            {"id": 2, "role": "textfield", "name": "Password", "is_password": True},
        ]
        found = live.tool_find("send", els)
        self.assertTrue(found.ok)
        self.assertFalse(live.tool_find("password", els).ok)
        self.assertTrue(live.tool_act_ref(found.resolved_ref or "", "tap").ok)

        # Barge-in stops speaking and clears queued actions.
        live.assistant_speaking = True
        self.assertTrue(live.ingest_mic_pcm(_voiced_pcm()))
        self.assertFalse(live.assistant_speaking)
        self.assertEqual(live.barge_in_count, 1)

        # Spoken stop phrase blocks further act calls.
        self.assertTrue(live.ingest_transcript("ruk jao!"))
        self.assertFalse(live.tool_act_ref(found.resolved_ref or "", "tap").ok)

        # Local-voice-only refuses Live Session entirely.
        private_live = LiveSessionCoordinator(local_voice_only=True)
        with self.assertRaises(PermissionError):
            private_live.should_send_frame(1.0)


class OrgPolicyAndAuditTests(unittest.TestCase):
    def test_org_policy_enforces_floor(self) -> None:
        org = OrgPolicy(
            allowed_providers=("ollama",),
            force_local_only=True,
            allow_control_mode=False,
            force_confirmations=True,
            blocked_apps=frozenset({"keepass", "1password"}),
            require_audit_log=True,
        )
        # User cannot turn confirmations off when org forces them.
        effective_confirm = org.validate_session(
            mode=ExecutionMode.SILENT,
            planner_spec="ollama:local",
            target_app="notepad.exe",
            user_confirmations_requested=False,
        )
        self.assertTrue(effective_confirm)

        with self.assertRaises(PermissionError):
            org.validate_session(mode=ExecutionMode.CONTROL, planner_spec="ollama:local")
        with self.assertRaises(PermissionError):
            org.validate_session(mode=ExecutionMode.SILENT, planner_spec="ollama:local", target_app="KeePass.exe")
        with self.assertRaises(EgressDeniedError):
            org.validate_session(mode=ExecutionMode.SILENT, planner_spec="openai:gpt-test")

    def test_audit_hash_chain_detects_tampering_and_redacts_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "audit.jsonl"
            logger = AuditLogger(path)
            logger.record("action", actor="user", summary="used key sk-1234567890abcdefghijklmnop", outcome="allow")
            logger.record("approval", actor="user", summary="declined delete", outcome="deny")
            content = path.read_text(encoding="utf-8")
            self.assertNotIn("sk-1234567890", content)
            self.assertTrue(verify_audit_chain(path))

            # Tamper with one character in line 1 and verify chain fails.
            tampered = content.replace("declined delete", "approved delete")
            path.write_text(tampered, encoding="utf-8")
            self.assertFalse(verify_audit_chain(path))


class UpdateManifestTests(unittest.TestCase):
    def test_manifest_and_artifact_verification(self) -> None:
        artifact = b"deskpilot-release-binary"
        sha = hashlib.sha256(artifact).hexdigest()
        self.assertTrue(verify_artifact_sha256(artifact, sha))
        self.assertFalse(verify_artifact_sha256(b"corrupted", sha))

        manifest = {
            "version": "0.2.0",
            "platform": "windows",
            "url": "https://releases.example.com/deskpilot-0.2.0.msi",
            "sha256": sha,
            "key_id": "prod-2026",
            "signature": "deadbeef",
        }
        verified = verify_manifest(
            json.dumps(manifest),
            current_version="0.1.0",
            platform="windows",
            trusted_key_ids=frozenset({"prod-2026"}),
            signature_verifier=lambda _payload, sig, kid: sig == "deadbeef" and kid == "prod-2026",
        )
        self.assertEqual(verified.version, "0.2.0")

        # Reject downgrade, http URL, untrusted key, and bad signature.
        with self.assertRaises(UpdateValidationError):
            verify_manifest(
                json.dumps({**manifest, "version": "0.1.0"}),
                current_version="0.1.0",
                platform="windows",
                trusted_key_ids=frozenset({"prod-2026"}),
                signature_verifier=lambda _p, _s, _k: True,
            )
        with self.assertRaises(UpdateValidationError):
            verify_manifest(
                json.dumps({**manifest, "url": "http://insecure.example.com/a.msi"}),
                current_version="0.1.0",
                platform="windows",
                trusted_key_ids=frozenset({"prod-2026"}),
                signature_verifier=lambda _p, _s, _k: True,
            )
        with self.assertRaises(UpdateValidationError):
            verify_manifest(
                json.dumps({**manifest, "key_id": "unknown"}),
                current_version="0.1.0",
                platform="windows",
                trusted_key_ids=frozenset({"prod-2026"}),
                signature_verifier=lambda _p, _s, _k: True,
            )
        with self.assertRaises(UpdateValidationError):
            verify_manifest(
                json.dumps(manifest),
                current_version="0.1.0",
                platform="windows",
                trusted_key_ids=frozenset({"prod-2026"}),
                signature_verifier=lambda _p, _s, _k: False,
            )


if __name__ == "__main__":
    unittest.main()
