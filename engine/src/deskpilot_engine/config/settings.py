"""Typed configuration primitives for DeskPilot Engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class ExecutionMode(str, Enum):
    SIMULATE = "simulate"
    SILENT = "silent"
    CONTROL = "control"
    COACH = "coach"


class CaptureScope(str, Enum):
    DISPLAY = "display"
    APP_ONLY = "app_only"


class Platform(str, Enum):
    WINDOWS = "windows"
    MACOS = "macos"
    LINUX = "linux"


class CoordinateGrid(str, Enum):
    PIXELS = "pixels"
    NORM_1000 = "norm1000"


@dataclass(frozen=True)
class EngineSettings:
    """Session-level configuration with safe defaults."""

    host: str = "127.0.0.1"
    port: int = 9420
    default_mode: ExecutionMode = ExecutionMode.SIMULATE
    default_scope: CaptureScope = CaptureScope.DISPLAY
    coord_grid: CoordinateGrid = CoordinateGrid.PIXELS
    max_turns: int = 8
    max_session_seconds: float = 120.0
    max_consecutive_refusals: int = 3
    require_confirmations: bool = True
    allowed_providers: tuple[str, ...] = field(default_factory=tuple)
    local_only: bool = False
    excluded_apps: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if self.port < 1 or self.port > 65535:
            raise ValueError("port must be between 1 and 65535")
        if self.max_turns < 1:
            raise ValueError("max_turns must be >= 1")
        if self.max_consecutive_refusals < 1:
            raise ValueError("max_consecutive_refusals must be >= 1")
