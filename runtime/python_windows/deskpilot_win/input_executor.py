"""Windows input executor supporting simulate, silent, control (paced SendInput), and coach guards."""

from __future__ import annotations

import ctypes
import time
from dataclasses import dataclass, field
from typing import Any

from .displays import normalize_virtual_point, virtual_desktop_bounds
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
    MOUSEEVENTF_VIRTUALDESK,
    MOUSEEVENTF_WHEEL,
    MOUSEINPUT,
    POINT,
    WM_CHAR,
    WM_LBUTTONDOWN,
    WM_LBUTTONUP,
    is_windows,
)

WM_CLOSE = 0x0010

# Common Windows spoken app aliases -> executable, URI scheme, or Start Menu shortcut hint.
WINDOWS_APP_ALIASES: dict[str, str] = {
    "notepad": "notepad.exe",
    "note pad": "notepad.exe",
    "paint": "mspaint.exe",
    "microsoft paint": "mspaint.exe",
    "ms paint": "mspaint.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "excel": "excel.exe",
    "microsoft excel": "excel.exe",
    "word": "winword.exe",
    "microsoft word": "winword.exe",
    "powerpoint": "powerpnt.exe",
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "edge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "files": "explorer.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "powershell": "powershell.exe",
    "task manager": "taskmgr.exe",
    "snipping tool": "snippingtool.exe",
    "settings": "ms-settings:",
    "calendar": "outlookcal:",
    "mail": "outlookmail:",
    "whatsapp": "whatsapp:",
    "store": "ms-windows-store:",
    "microsoft store": "ms-windows-store:",
    "camera": "microsoft.windows.camera:",
    "clock": "ms-clock:",
    "photos": "ms-photos:",
    "vscode": "code",
    "vs code": "code",
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com",
    "linkedin": "https://www.linkedin.com",
    "twitter": "https://x.com",
    "netflix": "https://www.netflix.com",
    "spotify": "https://open.spotify.com",
    "amazon": "https://www.amazon.in",
    "flipkart": "https://www.flipkart.com",
    "maps": "https://maps.google.com",
    "browser": "chrome.exe",
}

_CLOSE_EXE_HINTS: dict[str, tuple[str, ...]] = {
    "notepad": ("notepad.exe",),
    "note pad": ("notepad.exe",),
    "paint": ("mspaint.exe",),
    "microsoft paint": ("mspaint.exe",),
    "ms paint": ("mspaint.exe",),
    "calculator": ("calculatorapp.exe", "calc.exe"),
    "calc": ("calculatorapp.exe", "calc.exe"),
    "excel": ("excel.exe",),
    "microsoft excel": ("excel.exe",),
    "word": ("winword.exe",),
    "powerpoint": ("powerpnt.exe",),
    "chrome": ("chrome.exe",),
    "google chrome": ("chrome.exe",),
    "browser": ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe"),
    "edge": ("msedge.exe",),
    "microsoft edge": ("msedge.exe",),
    "whatsapp": ("whatsapp.exe", "whatsapp.root.exe"),
    "calendar": ("olk.exe", "hxcalendarappimm.exe"),
}


def resolve_windows_launch_target(query: str) -> str | None:
    """Resolve a spoken Windows app name to an alias/URI, PATH binary, or Start Menu shortcut."""
    import os
    import shutil
    from pathlib import Path

    raw = query.strip()
    if not raw or ".." in raw:
        return None
    if raw.startswith("https://"):
        return raw

    low = raw.lower()
    if low in WINDOWS_APP_ALIASES:
        return WINDOWS_APP_ALIASES[low]

    if shutil.which(raw):
        return raw

    # Search Start Menu .lnk shortcuts for installed desktop apps.
    roots = [
        os.environ.get("APPDATA", ""),
        os.environ.get("PROGRAMDATA", ""),
    ]
    for base in roots:
        if not base:
            continue
        menu = Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        if not menu.exists():
            continue
        for lnk in menu.rglob("*.lnk"):
            stem = lnk.stem.lower()
            if stem == low or (len(low) >= 4 and low in stem):
                return str(lnk)
    return raw


def matches_close_target(query: str, exe_name: str, title: str) -> bool:
    """Strict match for close_app: exact exe alias/stem or exact window title (never loose substring)."""
    low = query.strip().lower()
    if not low:
        return False
    exe_low = exe_name.strip().lower()
    title_low = title.strip().lower()
    hint_exes = _CLOSE_EXE_HINTS.get(low, ())
    if hint_exes and exe_low in hint_exes:
        return True
    if exe_low.removesuffix(".exe") == low:
        return True
    if title_low == low:
        return True
    return False


# Pacing prevents lost or duplicated characters in Notepad and Electron apps.
CONTROL_CHAR_DELAY_S = 0.015
MAX_CONTROL_TYPE_CHARS = 1000

_VK_MAP: dict[str, int] = {
    "ctrl": 0x11,
    "shift": 0x10,
    "alt": 0x12,
    "win": 0x5B,
    "cmd": 0x5B,
    "meta": 0x5B,
    "super": 0x5B,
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
    # Function keys F1..F12
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    # US keyboard OEM virtual-key codes (never use ord() for punctuation!).
    ";": 0xBA,
    "=": 0xBB,
    ",": 0xBC,
    "-": 0xBD,
    ".": 0xBE,
    "/": 0xBF,
    "`": 0xC0,
    "[": 0xDB,
    "\\": 0xDC,
    "]": 0xDD,
    "'": 0xDE,
}


def resolve_vk(key: str) -> int:
    """Map a normalized DSL key token to its exact Win32 Virtual-Key code."""
    k = key.strip().lower()
    if k in _VK_MAP:
        return _VK_MAP[k]
    if len(k) == 1 and (("a" <= k <= "z") or ("0" <= k <= "9")):
        return ord(k.upper())
    return 0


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
    secure_regions: list[tuple[int, int, int, int]] = field(default_factory=list)
    stop_event: object | None = None  # optional threading.Event
    uia_bridge: object | None = None  # optional UiaBridge for background pattern execution

    def _is_stopped(self) -> bool:
        ev = self.stop_event
        return bool(ev is not None and ev.is_set())  # type: ignore[attr-defined]

    def _point_in_secure_region(self, x: int, y: int) -> bool:
        for sx, sy, sw, sh in self.secure_regions:
            if sx <= x <= sx + sw and sy <= y <= sy + sh:
                return True
        return False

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
        if self._is_stopped():
            return {"ok": False, "elapsed_ms": 0.0, "detail": "stopped"}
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
                    if self._is_stopped():
                        return {"ok": False, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "stopped"}
                    user32.PostMessageW(self.target_hwnd, WM_CHAR, ord(ch), 0)
                return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "posted_chars"}
            if len(text) > MAX_CONTROL_TYPE_CHARS:
                return {"ok": False, "elapsed_ms": 0.0, "detail": "control_type_exceeds_1000_chars"}
            for ch in text:
                if self._is_stopped():
                    return {"ok": False, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "stopped"}
                if ch == "\n":
                    ent_d = INPUT(type=INPUT_KEYBOARD)
                    ent_d.union.ki = KEYBDINPUT(wVk=0x0D, wScan=0, dwFlags=0, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG)
                    ent_u = INPUT(type=INPUT_KEYBOARD)
                    ent_u.union.ki = KEYBDINPUT(
                        wVk=0x0D, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG
                    )
                    if _send_inputs([ent_d, ent_u]) != 2:
                        return {"ok": False, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "sendinput_blocked_or_partial"}
                else:
                    down, up = build_unicode_key_pair(ch)
                    if _send_inputs([down, up]) != 2:
                        return {"ok": False, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "sendinput_blocked_or_partial"}
                time.sleep(CONTROL_CHAR_DELAY_S)
            return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "typed_paced"}

        if verb == "pointer_tap":
            x, y = int(args.get("x", 0)), int(args.get("y", 0))
            if self._point_in_secure_region(x, y):
                return {"ok": False, "elapsed_ms": 0.0, "detail": "secure_field_blocked"}
            button = str(args.get("button", "primary"))
            count = max(1, min(3, int(args.get("count", 1))))
            if self.mode == "silent":
                if not self.target_hwnd:
                    return {"ok": False, "elapsed_ms": 0.0, "detail": "no_bound_hwnd"}
                # Convert screen coordinates -> exact client coordinates of target window (H5).
                pt = POINT(x=x, y=y)
                if not user32.ScreenToClient(self.target_hwnd, ctypes.byref(pt)):
                    return {"ok": False, "elapsed_ms": 0.0, "detail": "screen_to_client_failed"}
                target_hwnd = self.target_hwnd
                child = user32.ChildWindowFromPointEx(self.target_hwnd, pt, 0x0001 | 0x0002)
                if child and child != self.target_hwnd:
                    # Re-map point into the resolved child window's client space.
                    cpt = POINT(x=x, y=y)
                    if user32.ScreenToClient(child, ctypes.byref(cpt)):
                        pt = cpt
                        target_hwnd = int(child)
                lparam = (int(pt.y) << 16) | (int(pt.x) & 0xFFFF)
                for _ in range(count):
                    user32.PostMessageW(target_hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lparam)
                    user32.PostMessageW(target_hwnd, WM_LBUTTONUP, 0, lparam)
                return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "posted_client_click"}
            vd = virtual_desktop_bounds()
            ax, ay = normalize_virtual_point(x, y, vd)
            dn_flag = MOUSEEVENTF_RIGHTDOWN if button == "secondary" else MOUSEEVENTF_LEFTDOWN
            up_flag = MOUSEEVENTF_RIGHTUP if button == "secondary" else MOUSEEVENTF_LEFTUP
            move = INPUT(type=INPUT_MOUSE)
            move.union.mi = MOUSEINPUT(
                dx=ax,
                dy=ay,
                mouseData=0,
                dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                time=0,
                dwExtraInfo=DESKPILOT_EVENT_TAG,
            )
            seq_items: list[INPUT] = [move]
            for _ in range(count):
                dn = INPUT(type=INPUT_MOUSE)
                dn.union.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=dn_flag, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG)
                up = INPUT(type=INPUT_MOUSE)
                up.union.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=up_flag, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG)
                seq_items.extend([dn, up])
            if _send_inputs(seq_items) != len(seq_items):
                return {"ok": False, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "sendinput_blocked_or_partial"}
            return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "clicked"}

        if verb == "wheel":
            dy = int(args.get("dy", 0))
            if self.mode == "control":
                inp = INPUT(type=INPUT_MOUSE)
                inp.union.mi = MOUSEINPUT(
                    dx=0, dy=0, mouseData=-dy, dwFlags=MOUSEEVENTF_WHEEL, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG
                )
                if _send_inputs([inp]) != 1:
                    return {"ok": False, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "sendinput_blocked_or_partial"}
                return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "wheeled"}
            return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "silent_wheel_noop"}

        if verb == "chord" and self.mode == "control":
            keys = [str(k).lower() for k in args.get("keys", [])]
            downs: list[INPUT] = []
            ups: list[INPUT] = []
            for key in keys:
                vk = resolve_vk(key)
                if not vk:
                    return {"ok": False, "elapsed_ms": 0.0, "detail": f"unmapped_key:{key}"}
                d = INPUT(type=INPUT_KEYBOARD)
                d.union.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=0, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG)
                u = INPUT(type=INPUT_KEYBOARD)
                u.union.ki = KEYBDINPUT(
                    wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG
                )
                downs.append(d)
                ups.insert(0, u)
            all_items = downs + ups
            if _send_inputs(all_items) != len(all_items):
                return {"ok": False, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "sendinput_blocked_or_partial"}
            return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "chord_sent"}

        if verb == "pause":
            remaining = max(0.0, min(10.0, int(args.get("ms", 0)) / 1000.0))
            while remaining > 0:
                if self._is_stopped():
                    return {"ok": False, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "stopped"}
                step = min(0.05, remaining)
                time.sleep(step)
                remaining -= step
            return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "paused"}

        if verb in {"tap", "select"}:
            el_id = int(args.get("element_id", -1))
            # H5: Prefer real background UIA Invoke/Toggle/Select/Focus patterns first.
            if self.uia_bridge is not None:
                pat_action = "focus" if verb == "select" else "invoke"
                res = self.uia_bridge.perform_pattern(el_id, pat_action, hwnd=self.target_hwnd)  # type: ignore[attr-defined]
                if res.get("ok"):
                    return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": res["detail"]}
                if res.get("code") == "secure_field_blocked":
                    return {"ok": False, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "secure_field_blocked"}
            center = self._element_center(el_id)
            if center is None:
                return {"ok": False, "elapsed_ms": 0.0, "detail": f"element_stale:{el_id}"}
            return self.execute("pointer_tap", {"x": center[0], "y": center[1], "button": "primary"}, simulate=False)

        if verb == "fill":
            el_id = int(args.get("element_id", -1))
            text = str(args.get("text", ""))
            # H5: Prefer real background UIA ValuePattern.SetValue (works without moving pointer).
            if self.uia_bridge is not None:
                res = self.uia_bridge.perform_pattern(el_id, "set_value", value=text, hwnd=self.target_hwnd)  # type: ignore[attr-defined]
                if res.get("ok"):
                    return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": res["detail"]}
                if res.get("code") == "secure_field_blocked":
                    return {"ok": False, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "secure_field_blocked"}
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
                vd = virtual_desktop_bounds()
                ax, ay = normalize_virtual_point(x, y, vd)
                move = INPUT(type=INPUT_MOUSE)
                move.union.mi = MOUSEINPUT(
                    dx=ax,
                    dy=ay,
                    mouseData=0,
                    dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                    time=0,
                    dwExtraInfo=DESKPILOT_EVENT_TAG,
                )
                if _send_inputs([move]) != 1:
                    return {"ok": False, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "sendinput_blocked_or_partial"}
            return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "moved"}

        if verb == "pointer_drag":
            x1, y1 = int(args.get("x1", 0)), int(args.get("y1", 0))
            x2, y2 = int(args.get("x2", 0)), int(args.get("y2", 0))
            if self.mode != "control":
                return {"ok": False, "elapsed_ms": 0.0, "detail": "drag_requires_control_mode"}
            vd = virtual_desktop_bounds()
            ax1, ay1 = normalize_virtual_point(x1, y1, vd)
            ax2, ay2 = normalize_virtual_point(x2, y2, vd)
            m1 = INPUT(type=INPUT_MOUSE)
            m1.union.mi = MOUSEINPUT(
                dx=ax1,
                dy=ay1,
                mouseData=0,
                dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                time=0,
                dwExtraInfo=DESKPILOT_EVENT_TAG,
            )
            dn = INPUT(type=INPUT_MOUSE)
            dn.union.mi = MOUSEINPUT(
                dx=0, dy=0, mouseData=0, dwFlags=MOUSEEVENTF_LEFTDOWN, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG
            )
            m2 = INPUT(type=INPUT_MOUSE)
            m2.union.mi = MOUSEINPUT(
                dx=ax2,
                dy=ay2,
                mouseData=0,
                dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                time=0,
                dwExtraInfo=DESKPILOT_EVENT_TAG,
            )
            up = INPUT(type=INPUT_MOUSE)
            up.union.mi = MOUSEINPUT(
                dx=0, dy=0, mouseData=0, dwFlags=MOUSEEVENTF_LEFTUP, time=0, dwExtraInfo=DESKPILOT_EVENT_TAG
            )
            if _send_inputs([m1, dn, m2, up]) != 4:
                return {"ok": False, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "sendinput_blocked_or_partial"}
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

            raw_target = str(args.get("text", "")).strip()
            target = resolve_windows_launch_target(raw_target)
            if not target:
                return {"ok": False, "elapsed_ms": 0.0, "detail": "launch_rejected"}
            if target.startswith("https://"):
                webbrowser.open(target)
                return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": "opened_url"}
            if hasattr(os, "startfile"):
                try:
                    os.startfile(target)  # type: ignore[attr-defined]
                    return {"ok": True, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": f"launched:{target}"}
                except OSError as exc:
                    return {
                        "ok": False,
                        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
                        "detail": f"launch_not_found:{raw_target}:{exc.strerror or 'not found'}",
                    }
            return {"ok": False, "elapsed_ms": 0.0, "detail": "launch_rejected"}

        if verb == "close_app":
            from .process_identity import list_visible_windows

            raw_target = str(args.get("text", "")).strip()
            windows = list_visible_windows(include_minimized=True)
            matched = [w for w in windows if matches_close_target(raw_target, w.exe_name, w.title)]
            if not matched:
                return {
                    "ok": False,
                    "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
                    "detail": f"app_not_open:{raw_target}",
                }
            # Close only the topmost matched window gracefully (never bulk-close unrelated windows).
            top = matched[0]
            if self.mode == "control":
                user32.SetForegroundWindow(top.hwnd)
            ok = bool(user32.PostMessageW(top.hwnd, WM_CLOSE, 0, 0))
            return {
                "ok": ok,
                "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
                "detail": f"closed_window:{top.exe_name}:{raw_target}" if ok else f"close_failed:{raw_target}",
            }

        return {"ok": False, "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2), "detail": f"unsupported:{verb}"}
