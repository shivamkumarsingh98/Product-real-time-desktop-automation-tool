"""End-to-end loopback WebSocket integration tests for DeskPilot Engine (M2)."""

from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine" / "src"))
sys.path.insert(0, str(ROOT / "fixtures" / "test-app-windows"))

from deskpilot_engine.config import EngineSettings, ExecutionMode
from deskpilot_engine.providers import ScriptedDemoProvider, StreamChunk, parse_sse_text_delta
from deskpilot_engine.providers.contracts import RetryDedupGuard
from deskpilot_engine.session import SessionCoordinator
from deskpilot_engine.transport import (
    Envelope,
    MediaFlags,
    MediaKind,
    client_proof,
    connect_ws_client,
    encode_media_frame,
    generate_nonce,
    generate_owner_token,
    start_ws_server,
    verify_engine_proof,
)
from fixture_app import CANARY_SECRET, FixtureAppModel


def _make_env(op: str, seq: int, sid: str, payload: dict[str, Any]) -> str:
    return Envelope(op=op, seq=seq, sid=sid, ts_ms=1000.0 + seq, payload=payload).to_json()


class ProviderHelperTests(unittest.TestCase):
    def test_retry_dedup_guard_and_sse_parser(self) -> None:
        guard = RetryDedupGuard()
        self.assertEqual(guard.accept(StreamChunk("fill @1 ", 0, attempt=0)), "fill @1 ")
        # Attempt 1 replays prefix then appends new line — only suffix passes.
        self.assertEqual(guard.accept(StreamChunk('fill @1 "hi"\n', 0, attempt=1)), '"hi"\n')
        self.assertEqual(guard.accept(StreamChunk("old", 0, attempt=0)), "")

        self.assertEqual(
            parse_sse_text_delta('data: {"choices":[{"delta":{"content":"tap @2"}}]}'),
            "tap @2",
        )
        self.assertEqual(parse_sse_text_delta('data: {"delta":"\\n"}'), "\n")
        self.assertIsNone(parse_sse_text_delta("data: [DONE]"))


class WebSocketE2ETests(unittest.IsolatedAsyncioTestCase):
    async def test_unauthenticated_client_rejected(self) -> None:
        token = generate_owner_token()
        coord = SessionCoordinator(owner_token=token)
        server, port = await start_ws_server("127.0.0.1", 0, coord.handle_peer)
        async with server:
            peer = await connect_ws_client("127.0.0.1", port)
            try:
                await peer.send_text(
                    _make_env("user.prompt", 1, "s1", {"text": "scroll down", "source": "typed"})
                )
                msg = await asyncio.wait_for(peer.recv(), timeout=2.0)
                self.assertIsNotNone(msg)
                env = json.loads(str(msg[1]))
                self.assertEqual(env["op"], "protocol.error")
                self.assertEqual(env["payload"]["code"], "unauthenticated")
            finally:
                await peer.close()

    async def test_full_silent_flow_password_shield_and_delete_approval(self) -> None:
        token = generate_owner_token()
        fixture = FixtureAppModel()
        provider = ScriptedDemoProvider(
            scripted_lines=[
                'fill @1 "quarterly revenue"',
                "tap @2",
                "tap @3",  # Secure password field — MUST be blocked.
                "tap @4",  # Delete button — MUST ask approval.
                'complete "all steps checked"',
            ],
            chunk_size=7,
        )
        settings = EngineSettings(default_mode=ExecutionMode.SILENT)
        coord = SessionCoordinator(owner_token=token, settings=settings, provider=provider)
        server, port = await start_ws_server("127.0.0.1", 0, coord.handle_peer)
        async with server:
            peer = await connect_ws_client("127.0.0.1", port)
            try:
                sid = "e2e-01"
                nonce = generate_nonce()
                await peer.send_text(
                    _make_env(
                        "session.open",
                        1,
                        sid,
                        {
                            "platform": "windows",
                            "mode": "silent",
                            "scope": "app_only",
                            "target_app": "fixture_app",
                            "capabilities": ["accessibility"],
                            "client_nonce": nonce,
                            "client_proof": client_proof(token, nonce),
                        },
                    )
                )
                ready_msg = await asyncio.wait_for(peer.recv(), timeout=2.0)
                ready = json.loads(str(ready_msg[1]))
                self.assertEqual(ready["op"], "session.ready")
                self.assertTrue(verify_engine_proof(token, nonce, ready["payload"]["engine_proof"]))
                self.assertEqual(ready["payload"]["egress_services"], [])

                # Send binary media frame + sanitized element table.
                media = encode_media_frame(
                    MediaKind.FRAME_JPEG,
                    b"\xff\xd8demo\xff\xd9",
                    capture_ts_us=5000,
                    flags=MediaFlags.APP_ONLY_MASKED,
                )
                await peer.send_bytes(media)
                els = fixture.snapshot_elements()
                self.assertNotIn(CANARY_SECRET, json.dumps(els))
                await peer.send_text(
                    _make_env(
                        "runtime.elements",
                        2,
                        sid,
                        {"snapshot_id": "snap-1", "frame_width": 640, "frame_height": 480, "elements": els},
                    )
                )
                # Ensure password control is omitted from wire payload and kept only locally.
                self.assertEqual([e["id"] for e in els], [1, 2, 4])
                self.assertEqual(len(fixture.secure_regions()), 1)

                # Instant command path first.
                await peer.send_text(_make_env("user.prompt", 3, sid, {"text": "scroll down", "source": "typed"}))
                seq = 4
                saw_instant_done = False
                while not saw_instant_done:
                    msg = await asyncio.wait_for(peer.recv(), timeout=2.0)
                    env = json.loads(str(msg[1]))
                    if env["op"] == "action.dispatch":
                        ack = fixture.apply_action(env["payload"]["verb"], env["payload"]["args"], simulate=False)
                        await peer.send_text(
                            _make_env("action.ack", seq, sid, {"action_id": env["payload"]["action_id"], **ack})
                        )
                        seq += 1
                    elif env["op"] == "job.status":
                        self.assertEqual(env["payload"]["status"], "completed")
                        saw_instant_done = True

                # Now run scripted planner turn with search, password block, and delete deny.
                await peer.send_text(_make_env("user.prompt", seq, sid, {"text": "run full check", "source": "typed"}))
                seq += 1
                approvals_seen: list[str] = []
                final_status: dict[str, Any] = {}
                while True:
                    msg = await asyncio.wait_for(peer.recv(), timeout=3.0)
                    env = json.loads(str(msg[1]))
                    if env["op"] == "action.dispatch":
                        verb = env["payload"]["verb"]
                        args = env["payload"]["args"]
                        # Verify password element @3 was never dispatched.
                        self.assertNotEqual(args.get("element_id"), 3)
                        ack = fixture.apply_action(verb, args, simulate=False)
                        await peer.send_text(
                            _make_env("action.ack", seq, sid, {"action_id": env["payload"]["action_id"], **ack})
                        )
                        seq += 1
                    elif env["op"] == "approval.ask":
                        approvals_seen.append(env["payload"]["summary"])
                        # User declines Delete Item.
                        await peer.send_text(
                            _make_env(
                                "approval.answer",
                                seq,
                                sid,
                                {"approval_id": env["payload"]["approval_id"], "approved": False},
                            )
                        )
                        seq += 1
                    elif env["op"] == "job.status":
                        final_status = env["payload"]
                        break

                self.assertEqual(fixture.search_text, "quarterly revenue")
                self.assertEqual(fixture.result_text, "Results for: quarterly revenue")
                self.assertFalse(fixture.item_deleted)
                self.assertEqual(approvals_seen, ["tap @4"])
                self.assertEqual(final_status["status"], "completed")
                self.assertEqual(final_status["executed"], 2)
                self.assertEqual(final_status["blocked"], 1)  # tap @3 rejected: absent from snapshot
                self.assertEqual(final_status["denied"], 1)
            finally:
                await peer.close()

    async def test_emergency_stop_cancels_active_session(self) -> None:
        token = generate_owner_token()
        coord = SessionCoordinator(owner_token=token)
        server, port = await start_ws_server("127.0.0.1", 0, coord.handle_peer)
        async with server:
            peer = await connect_ws_client("127.0.0.1", port)
            try:
                nonce = generate_nonce()
                await peer.send_text(
                    _make_env(
                        "session.open",
                        1,
                        "s-stop",
                        {
                            "platform": "macos",
                            "mode": "simulate",
                            "scope": "display",
                            "capabilities": [],
                            "client_nonce": nonce,
                            "client_proof": client_proof(token, nonce),
                        },
                    )
                )
                await asyncio.wait_for(peer.recv(), timeout=2.0)  # session.ready
                await peer.send_text(
                    _make_env(
                        "emergency.stop",
                        2,
                        "s-stop",
                        {"reason": "double_escape", "released_inputs": ["cmd"]},
                    )
                )
                msg = await asyncio.wait_for(peer.recv(), timeout=2.0)
                env = json.loads(str(msg[1]))
                self.assertEqual(env["op"], "job.status")
                self.assertEqual(env["payload"]["status"], "stopped")
                self.assertEqual(env["payload"]["summary"], "double_escape")
            finally:
                await peer.close()

    async def test_provider_error_stops_on_turn_one_cleanly(self) -> None:
        class _FailingProvider:
            name = "openrouter:bad-key"
            timing = ScriptedDemoProvider().timing

            async def stream_turn(self, request: Any) -> Any:
                raise RuntimeError("HTTP 401 from openrouter")
                yield  # pragma: no cover

        token = generate_owner_token()
        coord = SessionCoordinator(owner_token=token, provider=_FailingProvider())
        server, port = await start_ws_server("127.0.0.1", 0, coord.handle_peer)
        async with server:
            peer = await connect_ws_client("127.0.0.1", port)
            try:
                nonce = generate_nonce()
                await peer.send_text(
                    _make_env(
                        "session.open",
                        1,
                        "s-err",
                        {
                            "platform": "windows",
                            "mode": "control",
                            "scope": "display",
                            "capabilities": [],
                            "client_nonce": nonce,
                            "client_proof": client_proof(token, nonce),
                        },
                    )
                )
                await asyncio.wait_for(peer.recv(), timeout=2.0)  # session.ready
                await peer.send_text(_make_env("user.prompt", 2, "s-err", {"text": "do complex thing", "source": "typed"}))
                msg = await asyncio.wait_for(peer.recv(), timeout=2.0)
                env = json.loads(str(msg[1]))
                self.assertEqual(env["op"], "job.status")
                self.assertEqual(env["payload"]["status"], "error")
                self.assertEqual(env["payload"]["turns"], 1)
                self.assertIn("401", env["payload"]["summary"])
            finally:
                await peer.close()


if __name__ == "__main__":
    unittest.main()
