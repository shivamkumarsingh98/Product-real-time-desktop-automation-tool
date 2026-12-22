"""Windows UI element inspector with strict password/credential exclusion."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Any

from .win32_types import ES_PASSWORD, GWL_STYLE, RECT, is_windows

_CLASS_ROLE_MAP: dict[str, str] = {
    "button": "button",
    "edit": "textfield",
    "richedit": "textfield",
    "richedit20w": "textfield",
    "combobox": "combobox",
    "listbox": "list",
    "static": "label",
}


def is_password_style(class_name: str, style_bits: int) -> bool:
    """Return True when a classic Win32 Edit control carries ES_PASSWORD."""
    low = class_name.strip().lower()
    if low in {"edit", "richedit", "richedit20w"} and (style_bits & ES_PASSWORD):
        return True
    return False


def classify_win32_role(class_name: str) -> str:
    return _CLASS_ROLE_MAP.get(class_name.strip().lower(), "element")


def inspect_window_controls_with_masks(
    hwnd: int, *, origin: tuple[int, int] = (0, 0), max_items: int = 200
) -> tuple[list[dict[str, Any]], list[tuple[int, int, int, int]]]:
    """Return (wire_safe_elements, local_secure_regions); password controls never leave the runtime."""
    if not is_windows() or hwnd <= 0:
        return [], []
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    ox, oy = origin
    elements: list[dict[str, Any]] = []
    secure_regions: list[tuple[int, int, int, int]] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _visit(child: int, _lparam: int) -> bool:
        if len(elements) >= max_items:
            return False
        if not user32.IsWindowVisible(child):
            return True
        cls_buf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(child, cls_buf, 128)
        cls_name = cls_buf.value
        style = int(user32.GetWindowLongW(child, GWL_STYLE))
        is_pw = is_password_style(cls_name, style)
        rect = RECT()
        if not user32.GetWindowRect(child, ctypes.byref(rect)):
            return True
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if w <= 0 or h <= 0:
            return True
        bounds_tuple = (int(rect.left - ox), int(rect.top - oy), int(w), int(h))
        if is_pw:
            # SECURITY INVARIANT: Never read text and never send password elements over the wire.
            secure_regions.append(bounds_tuple)
            return True

        name = ""
        length = user32.GetWindowTextLengthW(child)
        if 0 < length <= 240:
            tbuf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(child, tbuf, length + 1)
            name = tbuf.value.strip()

        elements.append(
            {
                "id": len(elements) + 1,
                "role": classify_win32_role(cls_name),
                "name": name,
                "bounds": list(bounds_tuple),
                "enabled": bool(user32.IsWindowEnabled(child)),
                "focused": bool(user32.GetFocus() == child),
            }
        )
        return True

    user32.EnumChildWindows(hwnd, WNDENUMPROC(_visit), 0)
    return elements, secure_regions


def inspect_window_controls(hwnd: int, *, origin: tuple[int, int] = (0, 0), max_items: int = 200) -> list[dict[str, Any]]:
    """Enumerate schema-valid child Win32 controls (password controls omitted)."""
    elements, _ = inspect_window_controls_with_masks(hwnd, origin=origin, max_items=max_items)
    return elements


def invoke_foreground_button_uia(button_name: str, *, timeout_s: float = 4.0) -> bool:
    """Invoke a named button in the active foreground window via built-in .NET UIAutomationClient.

    Works on modern WinUI 3 dialogs (e.g. Windows 11 Notepad 'Don't save', 'Cancel',
    Camera 'Take photo') without requiring any third-party Python packages.
    """
    import subprocess

    target = button_name.strip()
    if not is_windows() or not target or len(target) > 80:
        return False
    escaped = target.replace("'", "''")
    script = (
        "Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes; "
        "Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; "
        "public static class WinFg { [DllImport(\"user32.dll\")] public static extern IntPtr GetForegroundWindow(); }'; "
        "$hwnd = [WinFg]::GetForegroundWindow(); "
        "if ($hwnd -eq [IntPtr]::Zero) { exit 1 }; "
        "$root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd); "
        "$cond = New-Object System.Windows.Automation.AndCondition("
        "  (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)),"
        f"  (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, '{escaped}'))"
        "); "
        "$btn = $root.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond); "
        "if ($null -eq $btn) { exit 2 }; "
        "$inv = $btn.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern); "
        "$inv.Invoke(); exit 0"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return False
