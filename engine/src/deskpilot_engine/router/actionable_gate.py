"""Actionable desktop command gate — stops random room chatter from triggering LLM hallucinations."""

from __future__ import annotations

import re

_ACTION_VERBS = frozenset(
    {
        "open",
        "launch",
        "start",
        "close",
        "quit",
        "exit",
        "minimize",
        "minimise",
        "maximize",
        "maximise",
        "restore",
        "click",
        "tap",
        "press",
        "hit",
        "type",
        "write",
        "put",
        "fill",
        "select",
        "choose",
        "scroll",
        "page",
        "zoom",
        "undo",
        "redo",
        "copy",
        "paste",
        "cut",
        "delete",
        "remove",
        "backspace",
        "enter",
        "escape",
        "esc",
        "save",
        "discard",
        "cancel",
        "go",
        "navigate",
        "search",
        "find",
        "play",
        "pause",
        "take",
        "capture",
        "photo",
        "add",
        "create",
        "new",
        "make",
        "draw",
        "switch",
        "tab",
        "refresh",
        "reload",
        "back",
        "forward",
        "yes",
        "no",
        "confirm",
        "ok",
        "okay",
        "send",
        "stop",
        "mute",
        "unmute",
        "volume",
        "rename",
        "row",
        "column",
        "cell",
        "sheet",
        "workbook",
        "document",
    }
)
_KNOWN_TARGET_WORDS = frozenset(
    {
        "notepad",
        "paint",
        "calculator",
        "calc",
        "excel",
        "word",
        "powerpoint",
        "chrome",
        "edge",
        "browser",
        "whatsapp",
        "camera",
        "calendar",
        "settings",
        "explorer",
        "files",
        "youtube",
        "google",
        "gmail",
        "github",
        "chatgpt",
        "instagram",
        "facebook",
        "linkedin",
        "twitter",
        "netflix",
        "spotify",
        "amazon",
        "flipkart",
        "maps",
    }
)
_WORD_RE = re.compile(r"[a-z0-9']+", re.I)


def is_actionable_command(text: str) -> bool:
    """Return True if transcript plausibly represents a desktop automation command or short reply."""
    words = [w.lower() for w in _WORD_RE.findall(text)]
    if not words:
        return False
    # Allow short direct answers (e.g. "Shivam", "Don't save", "2 plus 2").
    if len(words) <= 2 and any(w in _ACTION_VERBS or w in _KNOWN_TARGET_WORDS or w.isdigit() for w in words):
        return True
    # Any sentence containing a clear math expression or desktop verb/app is actionable.
    if any(w in _ACTION_VERBS or w in _KNOWN_TARGET_WORDS for w in words):
        return True
    if any(ch.isdigit() for ch in text) and any(op in text.lower() for op in ("+", "-", "*", "/", "plus", "minus", "times")):
        return True
    return False
