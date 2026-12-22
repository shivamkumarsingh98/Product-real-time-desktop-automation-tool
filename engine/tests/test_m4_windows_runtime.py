"""Unit tests for the pure-ctypes Windows Runtime MVP (deskpilot_win)."""

from __future__ import annotations

import ctypes
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine" / "src"))
sys.path.insert(0, str(ROOT / "runtime" / "python_windows"))

from deskpilot_engine.config import Platform
from deskpilot_engine.router import route_instant
from deskpilot_win.capture import CapturedImage, encode_bmp_rgb24, mask_outside_rects
from deskpilot_win.input_executor import (
    WindowsExecutor,
    build_unicode_key_pair,
    matches_close_target,
    resolve_windows_launch_target,
)
from deskpilot_win.killswitch import EscapeStopTracker
from deskpilot_win.process_identity import bind_target_app
from deskpilot_win.uia_reader import classify_win32_role, is_password_style
from deskpilot_win.win32_types import DESKPILOT_EVENT_TAG, ES_PASSWORD, INPUT


class WindowsRuntimeTests(unittest.TestCase):
    def test_password_style_and_role_classification(self) -> None:
        self.assertTrue(is_password_style("Edit", ES_PASSWORD | 0x0080))
        self.assertFalse(is_password_style("Edit", 0x0080))
        self.assertFalse(is_password_style("Button", ES_PASSWORD))
        self.assertEqual(classify_win32_role("Button"), "button")
        self.assertEqual(classify_win32_role("RichEdit20W"), "textfield")
        self.assertEqual(classify_win32_role("CustomWidget"), "element")

    def test_app_only_masking_thumb_and_bmp(self) -> None:
        # 4x4 bright white RGB image.
        white = bytes([255, 255, 255] * 16)
        img = CapturedImage(width=4, height=4, rgb_bytes=white)
        masked = mask_outside_rects(img, [(1, 1, 2, 2)])
        # Corner (0,0) must be black; center (1,1) stays white.
        self.assertEqual(masked.rgb_bytes[0:3], b"\x00\x00\x00")
        center_off = (1 * 4 + 1) * 3
        self.assertEqual(masked.rgb_bytes[center_off : center_off + 3], b"\xff\xff\xff")

        thumb = masked.to_grayscale_thumb(tw=4, th=4)
        self.assertEqual(len(thumb), 16)
        self.assertEqual(thumb[0], 0)
        self.assertEqual(thumb[5], 255)

        bmp = encode_bmp_rgb24(4, 4, masked.rgb_bytes)
        self.assertTrue(bmp.startswith(b"BM"))
        self.assertEqual(len(bmp), 14 + 40 + 4 * 4 * 3)

    def test_double_escape_tracker(self) -> None:
        tracker = EscapeStopTracker(window_s=1.0)
        # First press and hold should never trigger stop.
        self.assertFalse(tracker.feed_edge(True, 10.0))
        self.assertFalse(tracker.feed_edge(True, 10.2))
        self.assertFalse(tracker.feed_edge(False, 10.3))
        # Second press too late (1.5s gap) resets window.
        self.assertFalse(tracker.feed_edge(True, 11.5))
        self.assertFalse(tracker.feed_edge(False, 11.6))
        # Third press within 1.0s of second triggers stop.
        self.assertTrue(tracker.feed_edge(True, 12.1))
        self.assertFalse(tracker.feed_edge(False, 12.2))
        # After firing, a lone press does not re-trigger immediately.
        self.assertFalse(tracker.feed_edge(True, 12.3))

    def test_executor_guards_and_tagged_structs(self) -> None:
        coach = WindowsExecutor(mode="coach")
        with self.assertRaises(PermissionError):
            coach.execute("input", {"text": "hi"})

        sim = WindowsExecutor(mode="simulate")
        ack = sim.execute("pointer_tap", {"x": 10, "y": 20})
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["detail"], "simulated:pointer_tap")

        down, up = build_unicode_key_pair("A")
        self.assertEqual(down.union.ki.dwExtraInfo, DESKPILOT_EVENT_TAG)
        self.assertEqual(up.union.ki.dwExtraInfo, DESKPILOT_EVENT_TAG)
        self.assertEqual(down.union.ki.wScan, ord("A"))
        # On 64-bit Windows, INPUT must be 40 bytes.
        if sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(INPUT), 40)

    def test_shared_container_apps_blocked(self) -> None:
        with self.assertRaises(ValueError):
            bind_target_app("WindowsTerminal.exe")
        with self.assertRaises(ValueError):
            bind_target_app("ApplicationFrameHost")

    def test_app_aliases_article_stripping_and_close_routing(self) -> None:
        self.assertEqual(resolve_windows_launch_target("Paint"), "mspaint.exe")
        self.assertEqual(resolve_windows_launch_target("Microsoft Paint"), "mspaint.exe")
        self.assertEqual(resolve_windows_launch_target("calculator"), "calc.exe")
        self.assertEqual(resolve_windows_launch_target("WhatsApp"), "whatsapp:")
        self.assertEqual(resolve_windows_launch_target("Calendar"), "outlookcal:")

        self.assertEqual(route_instant("Open the calculator.", platform=Platform.WINDOWS).args["text"], "calculator")  # type: ignore[union-attr]
        self.assertEqual(route_instant("Open Chrome browser.", platform=Platform.WINDOWS).args["text"], "Chrome")  # type: ignore[union-attr]
        close_np = route_instant("Close notepad", platform=Platform.WINDOWS)
        self.assertIsNotNone(close_np)
        self.assertEqual(close_np.verb, "close_app")  # type: ignore[union-attr]
        self.assertEqual(close_np.args["text"], "notepad")  # type: ignore[union-attr]
        close_ex = route_instant("close the excel app", platform=Platform.WINDOWS)
        self.assertEqual(close_ex.verb, "close_app")  # type: ignore[union-attr]
        self.assertEqual(close_ex.args["text"], "excel")  # type: ignore[union-attr]
        self.assertIsNone(route_instant("close the action", platform=Platform.WINDOWS))

        self.assertTrue(matches_close_target("notepad", "Notepad.exe", "Untitled - Notepad"))
        self.assertTrue(matches_close_target("calculator", "CalculatorApp.exe", "Calculator"))
        self.assertTrue(matches_close_target("excel", "EXCEL.EXE", "Book1 - Excel"))
        self.assertFalse(matches_close_target("notepad", "chrome.exe", "Google"))


if __name__ == "__main__":
    unittest.main()
