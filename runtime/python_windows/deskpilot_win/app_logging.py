"""Rotating local log file for headless/no-console DeskPilot runs (~/.deskpilot/logs/app.log)."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .vault import CONFIG_DIR

LOG_DIR = CONFIG_DIR / "logs"
LOG_FILE = LOG_DIR / "app.log"
EVENTS_FILE = LOG_DIR / "voice_events.jsonl"


def get_app_logger(name: str = "deskpilot", *, log_path: Path | None = None) -> logging.Logger:
    """Return a logger writing to a size-bounded rotating file (5 MB × 2 backups)."""
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    target = log_path or LOG_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        target,
        maxBytes=5 * 1024 * 1024,
        backupCount=2,
        encoding="utf-8",
    )
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    handler.setFormatter(fmt)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger
