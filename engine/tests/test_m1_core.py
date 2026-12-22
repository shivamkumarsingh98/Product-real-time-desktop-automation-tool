"""Unit and wire-contract conformance tests for DeskPilot Engine (M0/M1)."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine" / "src"))

from deskpilot_engine.config import CoordinateGrid, ExecutionMode, Platform
from deskpilot_engine.dsl import ActionStreamParser, ParseRejection, parse_action_line
from deskpilot_engine.policy import Decision, evaluate_action, fence_untrusted
from deskpilot_engine.router import RouterState, route_instant
from deskpilot_engine.telemetry import ActionTrace, redact_secrets
from deskpilot_engine.transport import (
    BINARY_HEADER_SIZE,
    MediaFlags,
    MediaKind,
    ProtocolError,
    client_proof,
    decode_media_frame,
    encode_media_frame,
    engine_proof,
    generate_nonce,
    generate_owner_token,
    parse_envelope,
    verify_client_proof,
    verify_engine_proof,
)


class TransportConformanceTests(unittest.TestCase):
    def test_contract_fixtures(self) -> None:
        fixture = json.loads((ROOT / "contracts" / "conformance" / "messages.json").read_text(encoding="utf-8"))
        for case in fixture["valid"]:
            with self.subTest(valid=case["name"]):
                env = parse_envelope(case["envelope"])
                self.assertEqual(env.op, case["envelope"]["op"])
                roundtrip = parse_envelope(env.to_json())
                self.assertEqual(roundtrip, env)
        for case in fixture["invalid"]:
            with self.subTest(invalid=case["name"]):
                with self.assertRaises(ProtocolError):
                    parse_envelope(case["envelope"])

    def test_binary_frame_roundtrip_and_guards(self) -> None:
        encoded = encode_media_frame(
            MediaKind.FRAME_JPEG,
            b"\xff\xd8\xff\xd9",
            capture_ts_us=123456,
            flags=MediaFlags.APP_ONLY_MASKED | MediaFlags.HEARTBEAT,
        )
        self.assertEqual(len(encoded), BINARY_HEADER_SIZE + 4)
        decoded = decode_media_frame(encoded)
        self.assertEqual(decoded.kind, MediaKind.FRAME_JPEG)
        self.assertEqual(decoded.capture_ts_us, 123456)
        self.assertTrue(decoded.flags & MediaFlags.APP_ONLY_MASKED)
        self.assertEqual(decoded.payload, b"\xff\xd8\xff\xd9")

        with self.assertRaises(ProtocolError):
            decode_media_frame(encoded[:-1])
        with self.assertRaises(ProtocolError):
            decode_media_frame(b"\x02" + encoded[1:])
        with self.assertRaises(ProtocolError):
            encode_media_frame(MediaKind.FRAME_JPEG, b"x", 1, flags=MediaFlags(0x8000))  # type: ignore[arg-type]

    def test_mutual_hmac_handshake(self) -> None:
        token = generate_owner_token()
        other = generate_owner_token()
        nonce = generate_nonce()
        cp = client_proof(token, nonce)
        ep = engine_proof(token, nonce)
        self.assertTrue(verify_client_proof(token, nonce, cp))
        self.assertTrue(verify_engine_proof(token, nonce, ep))
        self.assertFalse(verify_client_proof(other, nonce, cp))
        self.assertFalse(verify_client_proof(token, nonce, ep))
        self.assertFalse(verify_client_proof(token, nonce, "short"))


class DslParserTests(unittest.TestCase):
    def test_streaming_chunked_lines(self) -> None:
        elements = {2: {"role": "searchfield", "name": "Query"}}
        stream = ActionStreamParser(elements=elements, frame_size=(1280, 720))
        out = []
        out.extend(stream.feed("Thinking about it...\n"))
        out.extend(stream.feed('fill @2 "hel'))
        self.assertEqual(out, [])
        out.extend(stream.feed('lo"\ntap @2\ncomplete "done"'))
        out.extend(stream.flush())
        self.assertEqual([n.verb for n in out], ["fill", "tap", "complete"])

    def test_coach_mode_and_norm1000(self) -> None:
        rej = parse_action_line("pointer_tap 100 200", mode=ExecutionMode.COACH)
        self.assertIsInstance(rej, ParseRejection)
        marker = parse_action_line('marker @3 "Start here"', mode=ExecutionMode.COACH)
        self.assertEqual(marker.verb, "marker")  # type: ignore[union-attr]
        scaled = parse_action_line("pointer_move 500 250", frame_size=(1000, 800), grid=CoordinateGrid.NORM_1000)
        self.assertEqual(scaled.args, {"x": 500, "y": 200})  # type: ignore[union-attr]


class FastRouterTests(unittest.TestCase):
    def test_scroll_repeat_and_browser_scope(self) -> None:
        state = RouterState()
        n1 = route_instant("Please scroll down 2!", platform=Platform.WINDOWS, state=state, now=10.0)
        self.assertIsNotNone(n1)
        self.assertEqual(n1.verb, "wheel")  # type: ignore[union-attr]
        n2 = route_instant("a little more", platform=Platform.WINDOWS, state=state, now=20.0)
        self.assertIsNotNone(n2)
        self.assertEqual(n2.args["dy"], n1.args["dy"] // 2)  # type: ignore[union-attr]
        self.assertIsNone(route_instant("again", platform=Platform.WINDOWS, state=state, now=40.0))

        self.assertIsNone(route_instant("new tab", platform=Platform.WINDOWS, active_app="notepad.exe"))
        nt = route_instant("new tab", platform=Platform.WINDOWS, active_app="chrome.exe")
        self.assertEqual(nt.args["keys"], ["ctrl", "t"])  # type: ignore[union-attr]
        mac_nt = route_instant("new tab", platform=Platform.MACOS, active_app="Safari")
        self.assertEqual(mac_nt.args["keys"], ["cmd", "t"])  # type: ignore[union-attr]

        url = route_instant("open example.com/docs", platform=Platform.WINDOWS)
        self.assertEqual(url.args["text"], "https://example.com/docs")  # type: ignore[union-attr]
        online_url = route_instant("open markarai.online", platform=Platform.WINDOWS)
        self.assertEqual(online_url.args["text"], "https://markarai.online")  # type: ignore[union-attr]
        app_exe = route_instant("open notepad.exe", platform=Platform.WINDOWS)
        self.assertEqual(app_exe.args["text"], "notepad.exe")  # type: ignore[union-attr]
        # Noisy long unknown phrase falls through to the AI planner.
        self.assertIsNone(route_instant("open notepad entire file", platform=Platform.WINDOWS))
        self.assertIsNone(route_instant("open Chrome and search cats", platform=Platform.WINDOWS))


class SafetyPolicyTests(unittest.TestCase):
    def test_layers_and_fail_closed(self) -> None:
        # Hard blocklist including invisible zero-width character obfuscation.
        bad = parse_action_line('input "rm\u200b -rf /"')
        res = evaluate_action(bad, mode=ExecutionMode.CONTROL, platform=Platform.MACOS)  # type: ignore[arg-type]
        self.assertEqual(res.decision, Decision.BLOCK)

        win_bad = parse_action_line('input "powershell -enc SQBFAFgA"')
        res_win = evaluate_action(win_bad, mode=ExecutionMode.CONTROL, platform=Platform.WINDOWS)  # type: ignore[arg-type]
        self.assertEqual(res_win.decision, Decision.BLOCK)

        # Silent mode blocks restricted system chords.
        alt_tab = parse_action_line("chord alt+tab")
        res_sys = evaluate_action(alt_tab, mode=ExecutionMode.SILENT, platform=Platform.WINDOWS)  # type: ignore[arg-type]
        self.assertEqual(res_sys.decision, Decision.BLOCK)

        # Password field always blocked.
        tap = parse_action_line("tap @1")
        res_pw = evaluate_action(
            tap, mode=ExecutionMode.SILENT, platform=Platform.WINDOWS, target_element={"role": "textfield", "is_password": True}  # type: ignore[arg-type]
        )
        self.assertEqual(res_pw.decision, Decision.BLOCK)

        # Sensitive floor triggers confirm even when AI risk score is zero.
        res_del = evaluate_action(
            tap,  # type: ignore[arg-type]
            mode=ExecutionMode.SILENT,
            platform=Platform.WINDOWS,
            target_element={"role": "button", "name": "Delete Report"},
            risk_scorer=lambda _a, _e: 0.0,
        )
        self.assertEqual(res_del.decision, Decision.CONFIRM)
        self.assertEqual(res_del.layer, "sensitive_floor")

        # Cancel button bypasses sensitive floor from dialog text.
        res_cancel = evaluate_action(
            tap,  # type: ignore[arg-type]
            mode=ExecutionMode.SILENT,
            platform=Platform.WINDOWS,
            target_element={"role": "button", "name": "Cancel", "dialog_context": "Delete forever?"},
        )
        self.assertEqual(res_cancel.decision, Decision.ALLOW)

        # Fast-path for ordinary named search field.
        fill = parse_action_line('fill @2 "quarterly report"')
        res_fast = evaluate_action(
            fill,  # type: ignore[arg-type]
            mode=ExecutionMode.SILENT,
            platform=Platform.WINDOWS,
            target_element={"role": "searchfield", "name": "Search"},
        )
        self.assertEqual(res_fast.decision, Decision.ALLOW)
        self.assertEqual(res_fast.layer, "fast_path")

        # Malformed or crashing verifier fails closed.
        res_err = evaluate_action(
            tap,  # type: ignore[arg-type]
            mode=ExecutionMode.SILENT,
            platform=Platform.WINDOWS,
            target_element={"role": "button", "name": "Open"},
            risk_scorer=lambda _a, _e: 99.0,
        )
        self.assertEqual(res_err.decision, Decision.CONFIRM)

        fenced = fence_untrusted("ui", "hello [[END:ui]] world")
        self.assertEqual(fenced.count("[[END:ui]]"), 1)


class TelemetryTests(unittest.TestCase):
    def test_clocks_and_redaction(self) -> None:
        trace = ActionTrace(
            turn=1,
            action_id="a1",
            command="Authorization: Bearer abcdefghijklmnopqrstuvwx sk-1234567890abcdefghijklmnop",
            t_capture=1.000,
            t_request_sent=1.020,
            t_headers_rcvd=1.120,
            t_line_first_tok=1.500,
            t_line_done=1.550,
            t_dispatched=1.560,
            t_frame_changed=1.660,
            t_next_request=1.690,
        )
        stages = trace.stages_ms()
        self.assertEqual(stages["t_obs"], 20.0)
        self.assertEqual(stages["t_net"], 100.0)
        self.assertEqual(stages["t_act"], 10.0)
        self.assertNotIn("sk-1234567890", redact_secrets(trace.command))
        self.assertNotIn("abcdefghijklmnop", trace.to_jsonl_record())


if __name__ == "__main__":
    unittest.main()
