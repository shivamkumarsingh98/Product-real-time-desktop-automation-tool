"""Windows input executor supporting simulate, silent, control (paced SendInput), and coach guards."""

from __future__ import annotations

import ctypes
import time
from dataclasses import dataclass, field
from typing import Any

from .win32_types import (
    DESKPILOT_EVENT_TAG,
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYBDINPUT,
    KEYEVENTF_KEYUP,
    KEYEVENTF_UNICODE,
    MK_LBUTTON,
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_WHEEL,
    MOUSEINPUT,
    WM_CHAR,
    WM_LBUTTONDOWN,
    WM_LBUTTONUP,
    is_windows,
)

# Pacing prevents lost or duplicated characters in Notepad and Electron apps.
CONTROL_CHAR_DELAY_S = 0.015
MAX_CONTROL_TYPE_CHARS = 1000

_VK_MAP: dict[str, int] = {
    "ctrl": 0x11,
    "shift": 0x10,
    "alt": 0x12,
    "win": 0x5B,
    "cmd": 0x5B,
    "enter": 0x0D,
    "esc": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pgup": 0x21,
    "pgdn": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
}


def build_unicode_key_pair(ch: str) -> tuple[INPUT, INPUT]:
    """Build tagged key-down and key-up SendInput structs for one Unicode code unit."""
    code = ord(ch)
    down = INPUT(
        type=INPUT_KEYBOARD,
    )
    down.union.ki = KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG)
    up = INPUT(
        type=INPUT_KEYBOARD,
    )
    up.union.ki = KEYBDINPUT(
        wVk=0,
        wScan=code,
        dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
        time=0,
        dwExtraInfo=DESKPILOT_EVENT_TAG,
    )
    return down, up


def _send_inputs(items: list[INPUT]) -> int:
    if not is_windows() or not items:
        return 0
    arr_type = INPUT * len(items)
    arr = arr_type(*items)
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    return int(user32.SendInput(len(items), arr, ctypes.sizeof(INPUT)))


@dataclass
class WindowsExecutor:
    """Executes approved actions respecting mode isolation and held-input tracking."""

    mode: str = "simulate"
    target_hwnd: int | None = None
    held_keys: set[str] = field(default_factory=set)
    element_bounds: dict[int, tuple[int, int, int, int]] = field(default_factory=dict)

    def update_elements(self, elements: list[dict[str, Any]]) -> None:
        self.element_bounds = {
            int(el["id"]): (
                int(el["bounds"][0]),
                int(el["bounds"][1]),
                int(el["bounds"][2]),
                int(el["bounds"][3]),
            )
            for el in elements
            if "id" in el and "bounds" in el and len(el["bounds"]) == 4
        }

    def _element_center(self, element_id: int) -> tuple[int, int] | None:
        b = self.element_bounds.get(element_id)
        if b is None:
            return None
        return (b[0] + b[2] // 2, b[1] + b[3] // 2)

    def _guard_mode(self, simulate: bool) -> bool:
        """Return True if action should only be simulated (no OS events injected)."""
        if self.mode == "coach":
            raise PermissionError("coach mode strictly forbids input injection")
        return simulate or self.mode == "simulate"

    def release_all(self) -> list[str]:
        released = sorted(self.held_keys)
        if is_windows() and released:
            ups: list[INPUT] = []
            for key in released:
                vk = _VK_MAP.get(key)
                if vk is not None:
                    inp = INPUT(type=INPUT_KEYBOARD)
                    inp.union.ki = KEYBDINPUT(
                        wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG
                    )
                    ups.append(inp)
            _send_inputs(ups)
        self.held_keys.clear()
        return released

    def execute(self, verb: str, args: dict[str, Any], *, simulate: bool = False) -> dict[str, Any]:
        t0 = time.monotonic()
        if self._guard_mode(simulate):
            return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": f"simulated:{verb}"}

        if not is_windows():
            return {"ok": False, "elapsed_ms": 0.0, "detail": "windows_only_executor"}

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]

        if verb == "input":
            text = str(args.get("text", ""))
            if self.mode == "silent":
                if not self.target_hwnd:
                    return {"ok": False, "elapsed_ms": 0.0, "detail": "no_bound_hwnd"}
                for ch in text:
                    user32.PostMessageW(self.target_hwnd, WM_CHAR, ord(ch), 0)
                return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "posted_chars"}
            if len(text) > MAX_CONTROL_TYPE_CHARS:
                return {"ok": False, "elapsed_ms": 0.0, "detail": "control_type_exceeds_1000_chars"}
            for ch in text:
                down, up = build_unicode_key_pair(ch)
                _send_inputs([down, up])
                time.sleep(CONTROL_CHAR_DELAY_S)
            return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "typed_paced"}

        if verb == "pointer_tap":
            x, y = int(args.get("x", 0)), int(args.get("y", 0))
            button = str(args.get("button", "primary"))
            if self.mode == "silent":
                if not self.target_hwnd:
                    return {"ok": False, "elapsed_ms": 0.0, "detail": "no_bound_hwnd"}
                lparam = (y << 16) | (x & 0xFFFF)
                user32.PostMessageW(self.target_hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lparam)
                user32.PostMessageW(self.target_hwnd, WM_LBUTTONUP, 0, lparam)
                return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "posted_click"}
            sw = max(1, int(user32.GetSystemMetrics(0)) - 1)
            sh = max(1, int(user32.GetSystemMetrics(1)) - 1)
            ax = int(x * 65535 / sw)
            ay = int(y * 65535 / sh)
            dn_flag = MOUSEEVENTF_RIGHTDOWN if button == "secondary" else MOUSEEVENTF_LEFTDOWN
            up_flag = MOUSEEVENTF_RIGHTUP if button == "secondary" else MOUSEEVENTF_LEFTUP
            move = INPUT(type=INPUT_MOUSE)
            move.union.mi = MOUSEINPUT(
                dx=ax, dy=ay, mouseData=0, dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG
            )
            dn = INPUT(type=INPUT_MOUSE)
            dn.union.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=dn_flag, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG)
            up = INPUT(type=INPUT_MOUSE)
            up.union.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=up_flag, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG)
            _send_inputs([move, dn, up])
            return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "clicked"}

        if verb == "wheel":
            dy = int(args.get("dy", 0))
            if self.mode == "control":
                inp = INPUT(type=INPUT_MOUSE)
                inp.union.mi = MOUSEINPUT(
                    dx=0, dy=0, mouseData=-dy, dwFlags=MOUSEEVENTF_WHEEL, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG
                )
                _send_inputs([inp])
                return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "wheeled"}
            return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "silent_wheel_noop"}

        if verb == "chord" and self.mode == "control":
            keys = [str(k).lower() for k in args.get("keys", [])]
            downs: list[INPUT] = []
            ups: list[INPUT] = []
            for key in keys:
                vk = _VK_MAP.get(key) or (ord(key.upper()) if len(key) == 1 else 0)
                if not vk:
                    continue
                d = INPUT(type=INPUT_KEYBOARD)
                d.union.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=0, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG)
                u = INPUT(type=INPUT_KEYBOARD)
                u.union.ki = KEYBDINPUT(
                    wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG
                )
                downs.append(d)
                ups.insert(0, u)
            _send_inputs(downs + ups)
            return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "chord_sent"}

        if verb == "pause":
            ms = max(0, min(10_000, int(args.get("ms", 0))))
            time.sleep(ms / 1000.0)
            return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": f"paused:{ms}"}

        if verb in {"tap", "select"}:
            el_id = int(args.get("element_id", -1))
            center = self._element_center(el_id)
            if center is None:
                return {"ok": False, "elapsed_ms": 0.0, "detail": f"element_stale:{el_id}"}
            return self.execute("pointer_tap", {"x": center[0], "y": center[1], "button": "primary"}, simulate=False)

        if verb == "fill":
            el_id = int(args.get("element_id", -1))
            text = str(args.get("text", ""))
            center = self._element_center(el_id)
            if center is None:
                return {"ok": False, "elapsed_ms": 0.0, "detail": f"element_stale:{el_id}"}
            click_ack = self.execute(
                "pointer_tap", {"x": center[0], "y": center[1], "button": "primary"}, simulate=False
            )
            if not click_ack.get("ok"):
                return click_ack
            return self.execute("input", {"text": text}, simulate=False)

        if verb == "pointer_move":
            x, y = int(args.get("x", 0)), int(args.get("y", 0))
            if self.mode == "control":
                sw = max(1, int(user32.GetSystemMetrics(0)) - 1)
                sh = max(1, int(user32.GetSystemMetrics(1)) - 1)
                move = INPUT(type=INPUT_MOUSE)
                move.union.mi = MOUSEINPUT(
                    dx=int(x * 65535 / sw),
                    dy=int(y * 65535 / sh),
                    mouseData=0,
                    dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE,
                    time=0,
                    dwExtraInfo=DESKPILOT_EVENT_TAG,
                )
                _send_inputs([move])
            return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "moved"}

        if verb == "pointer_drag":
            x1, y1 = int(args.get("x1", 0)), int(args.get("y1", 0))
            x2, y2 = int(args.get("x2", 0)), int(args.get("y2", 0))
            if self.mode != "control":
                return {"ok": False, "elapsed_ms": 0.0, "detail": "drag_requires_control_mode"}
            sw = max(1, int(user32.GetSystemMetrics(0)) - 1)
            sh = max(1, int(user32.GetSystemMetrics(1)) - 1)
            m1 = INPUT(type=INPUT_MOUSE)
            m1.union.mi = MOUSEINPUT(
                dx=int(x1 * 65535 / sw),
                dy=int(y1 * 65535 / sh),
                mouseData=0,
                dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE,
                time=0,
                dwExtraInfo=DESKPILOT_EVENT_TAG,
            )
            dn = INPUT(type=INPUT_MOUSE)
            dn.union.mi = MOUSEINPUT(
                dx=0, dy=0, mouseData=0, dwFlags=MOUSEEVENTF_LEFTDOWN, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG
            )
            m2 = INPUT(type=INPUT_MOUSE)
            m2.union.mi = MOUSEINPUT(
                dx=int(x2 * 65535 / sw),
                dy=int(y2 * 65535 / sh),
                mouseData=0,
                dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE,
                time=0,
                dwExtraInfo=DESKPILOT_EVENT_TAG,
            )
            up = INPUT(type=INPUT_MOUSE)
            up.union.mi = MOUSEINPUT(
                dx=0, dy=0, mouseData=0, dwFlags=MOUSEEVENTF_LEFTUP, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG
            )
            _send_inputs([m1, dn, m2, up])
            return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "dragged"}

        if verb in {"key_hold", "key_up"}:
            key = str(args.get("key", "")).lower()
            vk = _VK_MAP.get(key) or (ord(key.upper()) if len(key) == 1 else 0)
            if not vk or self.mode != "control":
                return {"ok": False, "elapsed_ms": 0.0, "detail": "key_hold_up_requires_control_mode"}
            inp = INPUT(type=INPUT_KEYBOARD)
            flags = KEYEVENTF_KEYUP if verb == "key_up" else 0
            inp.union.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG)
            _send_inputs([inp])
            if verb == "key_hold":
                self.held_keys.add(key)
            else:
                self.held_keys.discard(key)
            return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": verb}

        if verb == "launch":
            import os
            import webbrowser

            target = str(args.get("text", "")).strip()
            if target.startswith("https://"):
                webbrowser.open(target)
                return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "opened_url"}
            if hasattr(os, "startfile") and target and ".." not in target:
                os.startfile(target)  # type: ignore[attr-defined]
                return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "launched"}
            return {"ok": False, "elapsed_ms": 0.0, "detail": "launch_rejected"}

        return {"ok": False, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": f"unsupported:{verb}"}
