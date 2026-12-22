"""Windows process identity binding (PID + creation time) and window enumeration."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from .win32_types import FILETIME, PROCESS_QUERY_LIMITED_INFORMATION, RECT, is_windows

BLOCKED_CONTAINERS = frozenset({"applicationframehost.exe", "windowsterminal.exe"})


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    pid: int
    title: str
    exe_name: str
    bounds: tuple[int, int, int, int]  # (x, y, width, height)


@dataclass(frozen=True)
class BoundProcess:
    pid: int
    creation_time_100ns: int
    exe_name: str


def _filetime_to_int(ft: FILETIME) -> int:
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


def query_process_identity(pid: int) -> BoundProcess | None:
    """Read (pid, creation_time, exe_name) or None if exited/inaccessible."""
    if not is_windows() or pid <= 0:
        return None
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        exit_code = wintypes.DWORD()
        if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) and exit_code.value != 259:
            return None
        created, exited, kernel, user = FILETIME(), FILETIME(), FILETIME(), FILETIME()
        if not kernel32.GetProcessTimes(
            handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)
        ):
            return None
        buf_len = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        exe_name = ""
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
            exe_name = Path(buf.value).name
        return BoundProcess(pid=pid, creation_time_100ns=_filetime_to_int(created), exe_name=exe_name)
    finally:
        kernel32.CloseHandle(handle)


def verify_process_alive(bound: BoundProcess) -> bool:
    """Fail-closed check ensuring the bound PID has not exited or been reused."""
    current = query_process_identity(bound.pid)
    if current is None:
        return False
    return current.creation_time_100ns == bound.creation_time_100ns


def list_visible_windows(*, include_minimized: bool = False) -> list[WindowInfo]:
    """Enumerate visible top-level windows in Z-order (optionally including minimized)."""
    if not is_windows():
        return []
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    results: list[WindowInfo] = []
    proc_cache: dict[int, str] = {}

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        if not include_minimized and user32.IsIconic(hwnd):
            return True
        rect = RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return True
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if not include_minimized and (w <= 0 or h <= 0):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value not in proc_cache:
            info = query_process_identity(pid.value)
            proc_cache[pid.value] = info.exe_name if info else ""
        results.append(
            WindowInfo(
                hwnd=int(hwnd),
                pid=int(pid.value),
                title=title,
                exe_name=proc_cache[pid.value],
                bounds=(int(rect.left), int(rect.top), int(w), int(h)),
            )
        )
        return True

    user32.EnumWindows(WNDENUMPROC(_callback), 0)
    return results


def bind_target_app(app_query: str) -> tuple[BoundProcess, list[WindowInfo]]:
    """Bind to the topmost visible running instance of `app_query`."""
    needle = app_query.strip().lower().removesuffix(".exe")
    if not needle:
        raise ValueError("target app name cannot be empty")
    if f"{needle}.exe" in BLOCKED_CONTAINERS:
        raise ValueError(f"shared host container '{app_query}' cannot be bound safely in app_only scope")
    windows = list_visible_windows()
    matched = [
        w for w in windows if w.exe_name.lower().removesuffix(".exe") == needle
    ]
    if not matched:
        raise RuntimeError(f"no visible window matched target app '{app_query}'")
    chosen_pid = matched[0].pid
    bound = query_process_identity(chosen_pid)
    if bound is None:
        raise RuntimeError(f"failed to read process identity for pid {chosen_pid}")
    pid_windows = [w for w in matched if w.pid == chosen_pid]
    return bound, pid_windows
