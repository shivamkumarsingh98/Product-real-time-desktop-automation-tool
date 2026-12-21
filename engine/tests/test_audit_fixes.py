"""Regression tests verifying every fix from docs/AUDIT_REPORT.md."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine" / "src"))
sys.path.insert(0, str(ROOT / "runtime" / "python_windows"))

from deskpilot_engine.app_profiles import AppProfileStore
from deskpilot_engine.config import ExecutionMode
from deskpilot_engine.dsl import ParseRejection, parse_action_line
from deskpilot_engine.mcp_gateway import McpGateway
from deskpilot_engine.policy import OrgPolicy
from deskpilot_engine.providers import ScriptedDemoProvider
from deskpilot_engine.session import SessionCoordinator
from deskpilot_engine.session.consent import ConsentLedger
from deskpilot_engine.telemetry import AuditLogger, verify_audit_chain
from deskpilot_engine.transport import (
    Envelope,
    ProtocolError,
    client_proof,
    connect_ws_client,
    generate_nonce,
    generate_owner_token,
    parse_envelope,
    start_ws_server,
)
from deskpilot_engine.updates import make_ed25519_verifier, verify_manifest
from deskpilot_engine.workflows import SavedWorkflow, WorkflowStep
from deskpilot_win.capture import CapturedImage
from deskpilot_win.input_executor import WindowsExecutor


def _env(op: str, seq: int, sid: str, payload: dict[str, Any]) -> str:
    return Envelope(op=op, seq=seq, sid=sid, ts_ms=1000.0 + seq, payload=payload).to_json()


class AuditFixUnitTests(unittest.TestCase):
    def test_all_codec_payload_validators(self) -> None:
        # Reject unknown `is_password` field inside runtime.elements.
        with self.assertRaises(ProtocolError):
            parse_envelope(
                {
                    "op": "runtime.elements",
                    "seq": 1,
                    "sid": "s1",
                    "ts_ms": 1,
                    "payload": {
                        "snapshot_id": "snap-1",
                        "frame_width": 800,
                        "frame_height": 600,
                        "elements": [
                            {"id": 1, "role": "textfield", "bounds": [0, 0, 10, 10], "enabled": True, "focused": False, "is_password": True}
                        ],
                    },
                }
            )
        # Valid payloads pass.
        for op, payload in (
            ("session.mode", {"mode": "coach"}),
            ("action.ack", {"action_id": "a1", "ok": True, "elapsed_ms": 1.2}),
            ("action.reject", {"action_id": "a1", "code": "secure_field", "reason": "blocked"}),
            ("approval.ask", {"approval_id": "p1", "summary": "tap @4", "reason": "risk", "timeout_s": 30}),
            ("approval.answer", {"approval_id": "p1", "approved": False}),
        ):
            env = parse_envelope({"op": op, "seq": 1, "sid": "s1", "ts_ms": 1, "payload": payload})
            self.assertEqual(env.op, op)

        # Invalid reject code and bad approval timeout rejected.
        with self.assertRaises(ProtocolError):
            parse_envelope(
                {"op": "action.reject", "seq": 1, "sid": "s1", "ts_ms": 1, "payload": {"action_id": "a1", "code": "made_up", "reason": "x"}}
            )
        with self.assertRaises(ProtocolError):
            parse_envelope(
                {"op": "approval.ask", "seq": 1, "sid": "s1", "ts_ms": 1, "payload": {"approval_id": "p1", "summary": "x", "reason": "y", "timeout_s": 2}}
            )

    def test_strict_dsl_coach_verbs(self) -> None:
        m = parse_action_line('marker 100 200 "Click here"', mode=ExecutionMode.COACH)
        self.assertEqual(m.args, {"x": 100, "y": 200, "label": "Click here"})  # type: ignore[union-attr]
        b = parse_action_line('box 10 20 100 50 "Area"', mode=ExecutionMode.COACH)
        self.assertEqual(b.args, {"x": 10, "y": 20, "w": 100, "h": 50, "label": "Area"})  # type: ignore[union-attr]
        e = parse_action_line("ellipse 10 20 80 40", mode=ExecutionMode.COACH)
        self.assertEqual(e.args, {"x": 10, "y": 20, "w": 80, "h": 40})  # type: ignore[union-attr]
        s = parse_action_line('step_badge 1 @4 "Submit"', mode=ExecutionMode.COACH)
        self.assertEqual(s.args, {"step": 1, "element_id": 4, "label": "Submit"})  # type: ignore[union-attr]
        self.assertIsInstance(parse_action_line("box 10 20 0 50", mode=ExecutionMode.COACH), ParseRejection)
        self.assertIsInstance(parse_action_line("ellipse 10 20", mode=ExecutionMode.COACH), ParseRejection)

    def test_real_ed25519_manifest_verification(self) -> None:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

        priv = Ed25519PrivateKey.generate()
        pub_raw = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        fields = {
            "version": "0.2.0",
            "platform": "windows",
            "url": "https://releases.example.com/deskpilot-0.2.0.msi",
            "sha256": hashlib.sha256(b"payload").hexdigest(),
            "key_id": "prod-ed25519",
        }
        canonical = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode("utf-8")
        sig_hex = priv.sign(canonical).hex()
        manifest = {**fields, "signature": sig_hex}
        verifier = make_ed25519_verifier({"prod-ed25519": pub_raw})
        parsed = verify_manifest(
            json.dumps(manifest),
            current_version="0.1.0",
            platform="windows",
            trusted_key_ids=frozenset({"prod-ed25519"}),
            signature_verifier=verifier,
        )
        self.assertEqual(parsed.version, "0.2.0")

        # Tampered version fails real cryptographic check.
        tampered = {**manifest, "version": "0.9.9"}
        with self.assertRaises(Exception):
            verify_manifest(
                json.dumps(tampered),
                current_version="0.1.0",
                platform="windows",
                trusted_key_ids=frozenset({"prod-ed25519"}),
                signature_verifier=verifier,
            )

    def test_mcp_jsonrpc_loop_and_windows_jpeg_encoding(self) -> None:
        gw = McpGateway()
        init = gw.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(init["result"]["serverInfo"]["name"], "deskpilot-mcp")  # type: ignore[index]
        tools = gw.handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertGreaterEqual(len(tools["result"]["tools"]), 5)  # type: ignore[index]
        call = gw.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "deskpilot_observe", "arguments": {}}}
        )
        self.assertFalse(call["result"]["isError"])  # type: ignore[index]
        self.assertIsNone(gw.handle_jsonrpc({"jsonrpc": "2.0", "method": "notifications/initialized"}))

        img = CapturedImage(width=8, height=8, rgb_bytes=bytes([120, 140, 160] * 64))
        jpg = img.encode_jpeg()
        self.assertTrue(jpg.startswith(b"\xff\xd8"))

        ex = WindowsExecutor(mode="simulate")
        ex.update_elements([{"id": 1, "bounds": [10, 20, 100, 30]}])
        self.assertEqual(ex._element_center(1), (60, 35))
        self.assertTrue(ex.execute("tap", {"element_id": 1})["ok"])


class CoordinatorWiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_org_policy_consent_audit_mode_and_workflow_wired(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            audit_path = Path(tmp) / "audit.jsonl"
            audit = AuditLogger(audit_path)
            consent = ConsentLedger()
            profiles = AppProfileStore()
            profiles.add_note("notepad", "Always stay concise")
            org = OrgPolicy(allowed_providers=("demo", "openai"), allow_control_mode=False, force_confirmations=True)
            wf = SavedWorkflow(
                name="quick find",
                target_app="notepad",
                steps=[WorkflowStep(kind="tap_element", role="button", label="Search")],
            )
            token = generate_owner_token()
            coord = SessionCoordinator(
                owner_token=token,
                provider=ScriptedDemoProvider(name="openai:mock"),
                org_policy=org,
                consent_ledger=consent,
                audit_logger=audit,
                app_profiles=profiles,
                workflows={"quick find": wf},
            )
            server, port = await start_ws_server("127.0.0.1", 0, coord.handle_peer)
            async with server:
                peer = await connect_ws_client("127.0.0.1", port)
                try:
                    nonce = generate_nonce()
                    # OrgPolicy blocks control mode.
                    await peer.send_text(
                        _env(
                            "session.open",
                            1,
                            "s-w",
                            {
                                "platform": "windows",
                                "mode": "control",
                                "scope": "app_only",
                                "target_app": "notepad",
                                "capabilities": [],
                                "client_nonce": nonce,
                                "client_proof": client_proof(token, nonce),
                            },
                        )
                    )
                    msg = await asyncio.wait_for(peer.recv(), timeout=2.0)
                    err = json.loads(str(msg[1]))
                    self.assertEqual(err["op"], "protocol.error")
                    self.assertEqual(err["payload"]["code"], "policy_denied")
                finally:
                    await peer.close()

                # Now open in silent mode; consent required before hosted planner runs.
                peer2 = await connect_ws_client("127.0.0.1", port)
                try:
                    nonce2 = generate_nonce()
                    await peer2.send_text(
                        _env(
                            "session.open",
                            1,
                            "s-w2",
                            {
                                "platform": "windows",
                                "mode": "silent",
                                "scope": "app_only",
                                "target_app": "notepad",
                                "capabilities": [],
                                "client_nonce": nonce2,
                                "client_proof": client_proof(token, nonce2),
                            },
                        )
                    )
                    ready = json.loads(str((await asyncio.wait_for(peer2.recv(), timeout=2.0))[1]))
                    self.assertEqual(ready["op"], "session.ready")
                    self.assertEqual(ready["payload"]["egress_services"], ["openai:mock"])

                    # Runtime mode switch works while idle.
                    await peer2.send_text(_env("session.mode", 2, "s-w2", {"mode": "simulate"}))
                    mode_msg = json.loads(str((await asyncio.wait_for(peer2.recv(), timeout=2.0))[1]))
                    self.assertEqual(mode_msg["payload"]["status"], "mode_changed")

                    # Without consent, planner prompt returns consent_required.
                    await peer2.send_text(_env("user.prompt", 3, "s-w2", {"text": "summarize screen", "source": "typed"}))
                    c_msg = json.loads(str((await asyncio.wait_for(peer2.recv(), timeout=2.0))[1]))
                    self.assertEqual(c_msg["payload"]["status"], "consent_required")

                    # Saved workflow `run quick find` runs directly against element table.
                    await peer2.send_text(
                        _env(
                            "runtime.elements",
                            4,
                            "s-w2",
                            {
                                "snapshot_id": "snap-1",
                                "frame_width": 800,
                                "frame_height": 600,
                                "elements": [
                                    {"id": 9, "role": "button", "name": "Search", "bounds": [10, 10, 80, 30], "enabled": True, "focused": False}
                                ],
                            },
                        )
                    )
                    await peer2.send_text(_env("user.prompt", 5, "s-w2", {"text": "run quick find", "source": "typed"}))
                    dispatch = json.loads(str((await asyncio.wait_for(peer2.recv(), timeout=2.0))[1]))
                    self.assertEqual(dispatch["op"], "action.dispatch")
                    self.assertEqual(dispatch["payload"]["args"]["element_id"], 9)
                    await peer2.send_text(
                        _env("action.ack", 6, "s-w2", {"action_id": dispatch["payload"]["action_id"], "ok": True, "elapsed_ms": 1.0})
                    )
                    wf_done = json.loads(str((await asyncio.wait_for(peer2.recv(), timeout=2.0))[1]))
                    self.assertEqual(wf_done["payload"]["status"], "completed")
                    self.assertEqual(wf_done["payload"]["summary"], "workflow:quick find")
                finally:
                    await peer2.close()

            self.assertTrue(verify_audit_chain(audit_path))


if __name__ == "__main__":
    unittest.main()
