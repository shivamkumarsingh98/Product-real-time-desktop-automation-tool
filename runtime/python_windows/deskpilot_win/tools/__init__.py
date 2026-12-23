"""Deterministic Windows automation tools (window control, Excel/Word COM, YouTube resolver)."""

from .office_com import OfficeComError, excel_add_sheet, excel_new_workbook, excel_select_cell, excel_write_cell
from .window_ops import SW_MAXIMIZE, SW_MINIMIZE, SW_RESTORE, WindowOpResult, apply_window_state
from .youtube_resolver import YouTubeResolveError, resolve_youtube_url

__all__ = [
    "OfficeComError",
    "SW_MAXIMIZE",
    "SW_MINIMIZE",
    "SW_RESTORE",
    "WindowOpResult",
    "YouTubeResolveError",
    "apply_window_state",
    "excel_add_sheet",
    "excel_new_workbook",
    "excel_select_cell",
    "excel_write_cell",
    "resolve_youtube_url",
]
