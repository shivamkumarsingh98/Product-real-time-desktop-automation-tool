"""Unit tests for v0.3.0 Windows architecture: window tracker, streaming mic, verifier, updater, native UIA."""

from __future__ import annotations

import array
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine" / "src"))
sys.path.insert(0, str(ROOT / "runtime" / "python_windows"))

from deskpilot_engine.verifier.state_check import (
    verify_app_closed,
    verify_app_opened,
    verify_window_title_contains,
)
from deskpilot_win.process_identity import WindowInfo
from deskpilot_win.streaming_mic import StreamingSegmenter, StreamingUtteranceConfig
from deskpilot_win.updater import is_newer_version, parse_semver, verify_file_sha256
from deskpilot_win.window_tracker import is_self_window, pick_target_window


def _pcm_chunk(amplitude: int, samples: int = 800) -> bytes:
    return array.array("h", [amplitude] * samples).tobytes()


class TestV030Architecture(unittest.TestCase):
    def test_window_tracker_excludes_self_and_consoles(self) -> None:
        self_win = WindowInfo(hwnd=1, pid=os.getpid(), exe_name="python.exe", title="App", bounds=(0, 0, 500, 400))
        pill = WindowInfo(hwnd=2, pid=999, exe_name="deskpilot-gui.exe", title="DeskPilot", bounds=(0, 0, 248, 46))
        ps = WindowInfo(hwnd=3, pid=888, exe_name="powershell.exe", title="PS", bounds=(0, 0, 900, 600))
        chrome = WindowInfo(hwnd=4, pid=777, exe_name="chrome.exe", title="YouTube", bounds=(0, 0, 1280, 720))

        self.assertTrue(is_self_window(self_win))
        self.assertTrue(is_self_window(pill))
        self.assertFalse(is_self_window(chrome))

        picked = pick_target_window([self_win, pill, ps, chrome], ignore_exes=frozenset({"powershell.exe"}))
        self.assertIsNotNone(picked)
        self.assertEqual(picked.exe_name, "chrome.exe")  # type: ignore[union-attr]

    def test_streaming_segmenter_endpoints_on_silence(self) -> None:
        cfg = StreamingUtteranceConfig(
            chunk_seconds=0.25,
            pre_roll_chunks=1,
            end_silence_seconds=0.50,
            max_utterance_seconds=5.0,
            vad_threshold=0.01,
        )
        seg = StreamingSegmenter(cfg)
        quiet = _pcm_chunk(10)
        loud = _pcm_chunk(2000)

        self.assertIsNone(seg.feed_chunk(quiet))
        self.assertIsNone(seg.feed_chunk(loud))
        self.assertIsNone(seg.feed_chunk(loud))
        self.assertIsNone(seg.feed_chunk(quiet))
        utt = seg.feed_chunk(quiet)
        self.assertIsNotNone(utt)
        assert utt is not None
        self.assertGreater(len(utt), len(loud))

    def test_state_check_verifiers(self) -> None:
        self.assertTrue(verify_app_opened("excel", ["chrome.exe", "EXCEL.EXE"]).verified)
        self.assertFalse(verify_app_opened("notepad", ["chrome.exe"]).verified)
        self.assertTrue(verify_app_closed("camera", ["chrome.exe"]).verified)
        self.assertFalse(verify_app_closed("camera", ["camera.exe"]).verified)
        self.assertTrue(verify_window_title_contains("gmail", "Inbox - Gmail - Chrome").verified)
        self.assertFalse(verify_window_title_contains("youtube", "Myntra Jackets").verified)

    def test_updater_semver_and_sha256(self) -> None:
        self.assertEqual(parse_semver("v0.3.1"), (0, 3, 1))
        self.assertTrue(is_newer_version("v0.3.1", "0.3.0"))
        self.assertFalse(is_newer_version("v0.3.0", "0.3.0"))
        self.assertFalse(is_newer_version("v0.2.5", "0.3.0"))

        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "setup.exe"
            f.write_bytes(b"deskpilot-test-binary")
            good_hash = hashlib.sha256(b"deskpilot-test-binary").hexdigest()
            self.assertTrue(verify_file_sha256(f, good_hash))
            self.assertFalse(verify_file_sha256(f, "0" * 64))


if __name__ == "__main__":
    unittest.main()
