"""Unit and integration tests for H4 (UIA COM), H5 (UIA patterns), H6 (cursor coords), H8 (multi-monitor), H16 (local vision)."""

from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine" / "src"))
sys.path.insert(0, str(ROOT / "runtime" / "python_windows"))

from deskpilot_engine.providers import ScriptedDemoProvider
from deskpilot_engine.session import SessionCoordinator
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
from deskpilot_win.displays import MonitorInfo, VirtualDesktop, monitor_for_rect, normalize_virtual_point
from deskpilot_win.input_executor import WindowsExecutor


class _FakeUiaBridge:
    def __init__(self, responses: dict[tuple[int, str], dict[str, Any]]) -> None:
        self._responses = responses
        self.calls: list[tuple[int, str, str]] = []

    def perform_pattern(self, element_id: int, action: str, *, value: str = "", hwnd: int | None = None) -> dict[str, Any]:
        self.calls.append((element_id, action, value))
        return self._responses.get((element_id, action), {"ok": False, "code": "pattern_unsupported", "detail": "none"})


class MultiMonitorTests(unittest.TestCase):
    def test_h8_virtual_desktop_normalization_with_negative_monitor(self) -> None:
        # Dual-monitor setup: left secondary (-1920..0), primary (0..1920).
        vd = VirtualDesktop(x=-1920, y=0, width=3840, height=1080)
        self.assertEqual(normalize_virtual_point(-1920, 0, vd), (0, 0))
        self.assertEqual(normalize_virtual_point(1919, 1079, vd), (65535, 65535))
        mid_x, mid_y = normalize_virtual_point(0, 540, vd)
        self.assertTrue(32000 <= mid_x <= 33500)
        self.assertTrue(32000 <= mid_y <= 33500)

        m_left = MonitorInfo(1, "DISPLAY2", (-1920, 0, 1920, 1080), (-1920, 0, 1920, 1040), False)
        m_main = MonitorInfo(2, "DISPLAY1", (0, 0, 1920, 1080), (0, 0, 1920, 1040), True)
        self.assertEqual(monitor_for_rect((-500, 100, 600, 400), [m_left, m_main]).device, "DISPLAY2")
        self.assertEqual(monitor_for_rect((100, 100, 800, 600), [m_left, m_main]).device, "DISPLAY1")


class UiaPatternExecutorTests(unittest.TestCase):
    def test_h5_executor_prefers_uia_patterns_and_blocks_secure_field(self) -> None:
        bridge = _FakeUiaBridge(
            {
                (2, "invoke"): {"ok": True, "detail": "uia:InvokePattern"},
                (1, "set_value"): {"ok": True, "detail": "uia:ValuePattern.SetValue"},
                (3, "invoke"): {"ok": False, "code": "secure_field_blocked", "detail": "password"},
            }
        )
        ex = WindowsExecutor(mode="silent", target_hwnd=12345, uia_bridge=bridge)
        if sys.platform != "win32":
            return
        r_tap = ex.execute("tap", {"element_id": 2})
        self.assertTrue(r_tap["ok"])
        self.assertEqual(r_tap["detail"], "uia:InvokePattern")

        r_fill = ex.execute("fill", {"element_id": 1, "text": "hello"})
        self.assertTrue(r_fill["ok"])
        self.assertEqual(r_fill["detail"], "uia:ValuePattern.SetValue")

        # Must short-circuit cleanly without falling back to pointer click.
        r_pw = ex.execute("tap", {"element_id": 3})
        self.assertFalse(r_pw["ok"])
        self.assertEqual(r_pw["detail"], "secure_field_blocked")
        self.assertEqual(bridge.calls, [(2, "invoke", ""), (1, "set_value", "hello"), (3, "invoke", "")])


class PointerAndLocalVisionWireTests(unittest.IsolatedAsyncioTestCase):
    def test_pointer_xy_schema_validation(self) -> None:
        ok_env = parse_envelope(
            {
                "op": "user.prompt",
                "seq": 1,
                "sid": "s1",
                "ts_ms": 1,
                "payload": {"text": "click", "source": "typed", "pointer_xy": [321, 654]},
            }
        )
        self.assertEqual(ok_env.payload["pointer_xy"], [321, 654])
        with self.assertRaises(ProtocolError):
            parse_envelope(
                {
                    "op": "user.prompt",
                    "seq": 1,
                    "sid": "s1",
                    "ts_ms": 1,
                    "payload": {"text": "click", "source": "typed", "pointer_xy": [1, 2, 3]},
                }
            )

    async def test_h6_cursor_coords_and_h16_local_vision_flag(self) -> None:
        token = generate_owner_token()
        # Local Ollama vision provider (hosted=[] but needs_vision=True!).
        coord = SessionCoordinator(owner_token=token, provider=ScriptedDemoProvider(name="ollama:qwen2.5vl"))
        server, port = await start_ws_server("127.0.0.1", 0, coord.handle_peer)
        async with server:
            peer = await connect_ws_client("127.0.0.1", port)
            try:
                nonce = generate_nonce()
                await peer.send_text(
                    Envelope(
                        op="session.open",
                        seq=1,
                        sid="s-h6",
                        ts_ms=1000.0,
                        payload={
                            "platform": "windows",
                            "mode": "simulate",
                            "scope": "display",
                            "capabilities": ["accessibility"],
                            "client_nonce": nonce,
                            "client_proof": client_proof(token, nonce),
                        },
                    ).to_json()
                )
                ready = json.loads(str((await asyncio.wait_for(peer.recv(), timeout=2.0))[1]))
                self.assertEqual(ready["op"], "session.ready")
                self.assertEqual(ready["payload"]["egress_services"], [])
                self.assertTrue(ready["payload"]["needs_vision"])

                # Send "click" with real cursor coordinates [321, 654].
                await peer.send_text(
                    Envelope(
                        op="user.prompt",
                        seq=2,
                        sid="s-h6",
                        ts_ms=1001.0,
                        payload={"text": "click", "source": "typed", "pointer_xy": [321, 654]},
                    ).to_json()
                )
                dispatch = json.loads(str((await asyncio.wait_for(peer.recv(), timeout=2.0))[1]))
                self.assertEqual(dispatch["op"], "action.dispatch")
                self.assertEqual(dispatch["payload"]["verb"], "pointer_tap")
                self.assertEqual(dispatch["payload"]["args"]["x"], 321)
                self.assertEqual(dispatch["payload"]["args"]["y"], 654)
            finally:
                await peer.close()

    async def test_no_fake_completion_on_denied_action_and_reply_forwarded(self) -> None:
        from deskpilot_engine.config import EngineSettings, ExecutionMode, Platform
        from deskpilot_engine.planner import PlannerLoop

        replies: list[str] = []

        async def _dispatch(_aid: str, _node: Any, _sim: bool) -> dict[str, Any]:
            return {"ok": True}

        async def _deny(_aid: str, _node: Any, _v: Any) -> bool:
            return False

        async def _reply(msg: str) -> None:
            replies.append(msg)

        loop = PlannerLoop(
            provider=ScriptedDemoProvider(
                scripted_lines=[
                    'reply "Which Chrome profile should I open?"',
                    'close_app "notepad"',
                    'complete "Closed Notepad as requested."',
                ]
            ),
            settings=EngineSettings(default_mode=ExecutionMode.CONTROL, max_turns=2),
            platform=Platform.WINDOWS,
            mode=ExecutionMode.CONTROL,
            dispatch_fn=_dispatch,
            approval_fn=_deny,
            reply_fn=_reply,
        )
        rep = await loop.run("close notepad", elements=[])
        self.assertEqual(rep.status, "denied")
        self.assertEqual(rep.executed, 0)
        self.assertEqual(rep.denied, 1)
        self.assertNotIn("Closed Notepad", rep.summary)
        self.assertEqual(replies, ["Which Chrome profile should I open?"])

    async def test_no_vision_env_sets_needs_vision_false(self) -> None:
        import os

        os.environ["DESKPILOT_NO_VISION"] = "1"
        try:
            token = generate_owner_token()
            coord = SessionCoordinator(owner_token=token, provider=ScriptedDemoProvider(name="openai-compatible:gpt-oss"))
            server, port = await start_ws_server("127.0.0.1", 0, coord.handle_peer)
            async with server:
                peer = await connect_ws_client("127.0.0.1", port)
                try:
                    nonce = generate_nonce()
                    await peer.send_text(
                        Envelope(
                            op="session.open",
                            seq=1,
                            sid="s-nv",
                            ts_ms=1000.0,
                            payload={
                                "platform": "windows",
                                "mode": "control",
                                "scope": "display",
                                "capabilities": [],
                                "client_nonce": nonce,
                                "client_proof": client_proof(token, nonce),
                            },
                        ).to_json()
                    )
                    ready = json.loads(str((await asyncio.wait_for(peer.recv(), timeout=2.0))[1]))
                    self.assertFalse(ready["payload"]["needs_vision"])
                finally:
                    await peer.close()
        finally:
            os.environ.pop("DESKPILOT_NO_VISION", None)


if __name__ == "__main__":
    unittest.main()
