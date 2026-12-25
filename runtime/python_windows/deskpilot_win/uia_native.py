"""Optional zero-PowerShell in-process Windows UIA reader (uses `uiautomation` if installed)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class NativeUiaSnapshot:
    elements: list[dict[str, Any]]
    secure_regions: list[tuple[int, int, int, int]]


def is_native_uia_available() -> bool:
    """Return True if in-process Python COM UIA (`uiautomation`) is installed."""
    try:
        import uiautomation  # type: ignore[import-not-found]  # noqa: F401

        return True
    except ImportError:
        return False


def snapshot_native_uia(
    hwnd: int,
    *,
    origin: tuple[int, int] = (0, 0),
    max_items: int = 120,
) -> NativeUiaSnapshot | None:
    """Fast in-process UIA snapshot without spawning PowerShell; returns None if unavailable."""
    try:
        import uiautomation as auto  # type: ignore[import-not-found]
    except ImportError:
        return None

    ox, oy = origin
    root = auto.ControlFromHandle(hwnd) if hwnd else auto.GetForegroundControl()
    if root is None:
        return None

    elements: list[dict[str, Any]] = []
    secure_regions: list[tuple[int, int, int, int]] = []
    queue: list[tuple[Any, int]] = [(root, 0)]
    next_id = 1
    visited = 0

    while queue and len(elements) < max_items and visited < 1500:
        ctrl, depth = queue.pop(0)
        visited += 1
        try:
            rect = ctrl.BoundingRectangle
            w = max(0, int(rect.right - rect.left))
            h = max(0, int(rect.bottom - rect.top))
            if getattr(ctrl, "IsPassword", False):
                if w > 0 and h > 0:
                    secure_regions.append((int(rect.left) - ox, int(rect.top) - oy, w, h))
                continue
            name = (getattr(ctrl, "Name", "") or "").strip()[:120]
            role = (getattr(ctrl, "ControlTypeName", "") or "element").replace("Control", "").lower()
            if depth > 0 and w > 0 and h > 0 and (name or role in {"button", "edit", "tabitem", "hyperlink"}):
                elements.append(
                    {
                        "id": next_id,
                        "role": role,
                        "name": name,
                        "bounds": [int(rect.left) - ox, int(rect.top) - oy, w, h],
                        "enabled": bool(getattr(ctrl, "IsEnabled", True)),
                        "focused": False,
                    }
                )
                next_id += 1
            if depth < 8:
                for child in ctrl.GetChildren():
                    queue.append((child, depth + 1))
        except Exception:
            continue

    return NativeUiaSnapshot(elements=elements, secure_regions=secure_regions)
