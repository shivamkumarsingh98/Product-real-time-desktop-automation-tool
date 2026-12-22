"""Multi-monitor display enumeration and virtual desktop coordinate mapping (H8).

Uses native Win32 EnumDisplayMonitors, GetMonitorInfoW, and virtual screen metrics
so secondary and negative-origin monitors work accurately for capture and input.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass

from .win32_types import RECT, is_windows

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
MONITORINFOF_PRIMARY = 0x00000001
CCHDEVICENAME = 32


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * CCHDEVICENAME),
    ]


@dataclass(frozen=True)
class MonitorInfo:
    """Geometry and identity for a single physical display."""

    index: int
    device: str
    bounds: tuple[int, int, int, int]  # (x, y, width, height) in virtual desktop pixels
    work_area: tuple[int, int, int, int]  # (x, y, width, height) excluding taskbar
    is_primary: bool

    def contains(self, x: int, y: int) -> bool:
        bx, by, bw, bh = self.bounds
        return bx <= x < bx + bw and by <= y < by + bh


@dataclass(frozen=True)
class VirtualDesktop:
    """Bounding box encompassing all connected displays."""

    x: int
    y: int
    width: int
    height: int

    def contains(self, px: int, py: int) -> bool:
        return self.x <= px < self.x + self.width and self.y <= py < self.y + self.height


def normalize_virtual_point(px: int, py: int, desktop: VirtualDesktop) -> tuple[int, int]:
    """Map physical desktop coordinates (px, py) into Win32 MOUSEEVENTF_VIRTUALDESK 0..65535 space."""
    w = max(1, desktop.width - 1)
    h = max(1, desktop.height - 1)
    clamped_x = max(desktop.x, min(px, desktop.x + desktop.width - 1))
    clamped_y = max(desktop.y, min(py, desktop.y + desktop.height - 1))
    norm_x = round((clamped_x - desktop.x) * 65535 / w)
    norm_y = round((clamped_y - desktop.y) * 65535 / h)
    return int(norm_x), int(norm_y)


def virtual_desktop_bounds() -> VirtualDesktop:
    """Query the full multi-monitor virtual desktop rectangle."""
    if not is_windows():
        return VirtualDesktop(x=0, y=0, width=1920, height=1080)
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    x = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    y = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    w = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    h = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    if w <= 0 or h <= 0:
        w = max(1, int(user32.GetSystemMetrics(SM_CXSCREEN)))
        h = max(1, int(user32.GetSystemMetrics(SM_CYSCREEN)))
        x, y = 0, 0
    return VirtualDesktop(x=x, y=y, width=w, height=h)


def list_monitors() -> list[MonitorInfo]:
    """Enumerate all active displays with bounds, work area, and primary flag."""
    if not is_windows():
        return [
            MonitorInfo(
                index=1,
                device="VIRTUAL1",
                bounds=(0, 0, 1920, 1080),
                work_area=(0, 0, 1920, 1040),
                is_primary=True,
            )
        ]

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    monitors: list[MonitorInfo] = []

    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(RECT),
        wintypes.LPARAM,
    )

    def _callback(hmon: int, _hdc: int, _lprect: object, _lparam: int) -> bool:
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if not user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            return True
        rm = info.rcMonitor
        rw = info.rcWork
        monitors.append(
            MonitorInfo(
                index=len(monitors) + 1,
                device=str(info.szDevice),
                bounds=(int(rm.left), int(rm.top), int(rm.right - rm.left), int(rm.bottom - rm.top)),
                work_area=(int(rw.left), int(rw.top), int(rw.right - rw.left), int(rw.bottom - rw.top)),
                is_primary=bool(info.dwFlags & MONITORINFOF_PRIMARY),
            )
        )
        return True

    user32.EnumDisplayMonitors(0, 0, MONITORENUMPROC(_callback), 0)
    if not monitors:
        w = max(1, int(user32.GetSystemMetrics(SM_CXSCREEN)))
        h = max(1, int(user32.GetSystemMetrics(SM_CYSCREEN)))
        monitors.append(
            MonitorInfo(index=1, device="DISPLAY1", bounds=(0, 0, w, h), work_area=(0, 0, w, h), is_primary=True)
        )
    return monitors


def monitor_for_rect(bounds: tuple[int, int, int, int], monitors: list[MonitorInfo] | None = None) -> MonitorInfo:
    """Choose the monitor showing the largest overlap area with `bounds`."""
    all_mons = monitors if monitors is not None else list_monitors()
    rx, ry, rw, rh = bounds
    best = all_mons[0]
    best_area = -1
    for mon in all_mons:
        mx, my, mw, mh = mon.bounds
        ox = max(0, min(rx + rw, mx + mw) - max(rx, mx))
        oy = max(0, min(ry + rh, my + mh) - max(ry, my))
        area = ox * oy
        if area > best_area:
            best_area = area
            best = mon
    return best
