"""Optional deterministic Excel/Word COM helpers (no brittle pixel clicking when pywin32 is present)."""

from __future__ import annotations

import re
from typing import Any

_CELL_REF_RE = re.compile(r"^[A-Za-z]{1,3}[1-9][0-9]{0,6}$")


class OfficeComError(RuntimeError):
    """Raised when Office COM automation is unavailable or fails."""


def _get_excel_app(*, create: bool = False) -> Any:
    try:
        import win32com.client  # type: ignore[import-not-found]
    except ImportError as exc:
        raise OfficeComError("pywin32 is not installed (install pywin32 to enable direct Excel COM)") from exc
    try:
        return win32com.client.GetActiveObject("Excel.Application")
    except Exception:
        if not create:
            raise OfficeComError("no active Excel instance found") from None
        app = win32com.client.Dispatch("Excel.Application")
        app.Visible = True
        return app


def validate_cell_ref(cell: str) -> str:
    """Validate an A1-style cell coordinate strictly before passing it to Excel COM."""
    norm = cell.strip().upper()
    if not _CELL_REF_RE.match(norm):
        raise ValueError(f"invalid Excel cell reference: {cell!r}")
    return norm


def excel_new_workbook() -> str:
    app = _get_excel_app(create=True)
    wb = app.Workbooks.Add()
    return str(wb.Name)


def excel_select_cell(cell: str) -> str:
    ref = validate_cell_ref(cell)
    app = _get_excel_app(create=False)
    app.ActiveSheet.Range(ref).Select()
    return ref


def excel_write_cell(cell: str, value: str) -> str:
    ref = validate_cell_ref(cell)
    app = _get_excel_app(create=False)
    app.ActiveSheet.Range(ref).Value = value
    return ref


def excel_add_sheet(name: str | None = None) -> str:
    app = _get_excel_app(create=False)
    ws = app.ActiveWorkbook.Sheets.Add()
    if name and name.strip():
        ws.Name = name.strip()[:31]
    return str(ws.Name)
