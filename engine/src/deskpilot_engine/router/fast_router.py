"""Deterministic zero-LLM fast router for common desktop commands."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from ..config import Platform
from ..dsl import ActionNode

REPEAT_WINDOW_SECONDS = 15.0
SCROLL_STEP_PX = 140
DEFAULT_SCROLL_STEPS = 3

_KNOWN_BROWSERS = frozenset(
    {
        "chrome",
        "google chrome",
        "edge",
        "microsoft edge",
        "msedge",
        "firefox",
        "mozilla firefox",
        "safari",
        "brave",
        "brave browser",
        "arc",
        "opera",
        "vivaldi",
        "chromium",
        "zen",
    }
)
_POLITE_LEAD = re.compile(r"^(?:please|hey|can you|could you)\s+", re.I)
_TRAILING_PUNCT = re.compile(r"[.!?]+$")
_MULTI_CLAUSE = re.compile(r"\b(?:and|then|after|before|until|because|if)\b|[,;]", re.I)
_SCROLL_RE = re.compile(r"^scroll\s+(up|down)(?:\s+(\d{1,2}))?$", re.I)
_PAGE_SCROLL_RE = re.compile(r"^page\s+(up|down)$", re.I)
_OPEN_RE = re.compile(r"^(?:open|start|launch)\s+(.+)$", re.I)
_CLOSE_RE = re.compile(r"^(?:close|quit|exit)\s+(.+)$", re.I)
_MINIMIZE_RE = re.compile(r"^(?:minimize|minimise)(?:\s+.+)?$", re.I)
_MAXIMIZE_RE = re.compile(
    r"^(?:(?:open|make|go|set)\s+)?(?:(?:it|this|window|app|screen)\s+)?"
    r"(?:maximize|maximise|big\s+screen|full\s*screen|fullscreen)(?:\s+.+)?$",
    re.I,
)
_RESTORE_RE = re.compile(r"^(?:restore|unmaximize|normal\s+screen|exit\s+full\s*screen)(?:\s+.+)?$", re.I)
_LEADING_ARTICLE = re.compile(r"^(?:the|a|an|my|new|fresh)\s+", re.I)
_TRAILING_NOISE = re.compile(r"\s+(?:browser|app|application|program|window)$", re.I)
_TYPE_RE = re.compile(r"^type\s+(.+)$", re.I)
_CLICK_RE = re.compile(r"^(?:(double|right)\s+)?click$", re.I)
_KNOWN_TLDS = (
    "com|org|net|io|dev|ai|app|gov|edu|in|co|online|site|store|tech|xyz|cloud|me|info|biz|"
    "club|shop|pro|live|studio|design|agency|digital|solutions|world|space|fun|gg|tv|cc|"
    "uk|us|de|fr|ca|au|eu|jp|sg|nl|se|no|es|it|br|ru|mx|za|ae"
)
_DOMAIN_RE = re.compile(
    rf"^[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:{_KNOWN_TLDS})(?:\.[a-z]{{2}})?(?:/\S*)?$",
    re.I,
)


_KNOWN_APP_WORDS = frozenset(
    {
        "notepad",
        "paint",
        "microsoft paint",
        "ms paint",
        "calculator",
        "calc",
        "excel",
        "microsoft excel",
        "word",
        "microsoft word",
        "powerpoint",
        "chrome",
        "google chrome",
        "edge",
        "microsoft edge",
        "explorer",
        "file explorer",
        "files",
        "cmd",
        "powershell",
        "settings",
        "calendar",
        "mail",
        "whatsapp",
        "store",
        "camera",
        "clock",
        "photos",
        "vscode",
        "vs code",
        "safari",
        "finder",
    }
)


def _clean_app_phrase(raw: str) -> str:
    cleaned = raw.strip()
    while (m := _LEADING_ARTICLE.match(cleaned)) is not None:
        cleaned = cleaned[m.end() :]
    cleaned = _TRAILING_NOISE.sub("", cleaned).strip()
    return cleaned


@dataclass
class RouterState:
    last_scroll_ts: float = 0.0
    last_scroll_dy: int = 0


def is_known_browser(app_name: str | None) -> bool:
    if not app_name:
        return False
    norm = app_name.strip().lower().removesuffix(".exe").strip()
    return norm in _KNOWN_BROWSERS


def _primary_mod(platform: Platform) -> str:
    return "cmd" if platform == Platform.MACOS else "ctrl"


def _quote(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def route_instant(
    text: str,
    *,
    platform: Platform,
    pointer_xy: tuple[int, int] = (960, 540),
    active_app: str | None = None,
    state: RouterState | None = None,
    now: float | None = None,
) -> ActionNode | None:
    """Match a short unambiguous request into an ActionNode without calling any LLM."""
    if not isinstance(text, str) or "\n" in text.strip():
        return None
    s = text.strip()
    while (m := _POLITE_LEAD.match(s)) is not None:
        s = s[m.end() :]
    s = _TRAILING_PUNCT.sub("", s).strip()
    # Normalize hyphenated command verbs from STT (e.g. "close-paint" -> "close paint").
    s = re.sub(r"^(open|close|quit|exit|start|launch|scroll|zoom|press)-", r"\1 ", s, flags=re.I)
    # Strip trailing filler words on single-key commands (e.g. "backspace on" -> "backspace").
    s = re.sub(r"^(backspace|enter|escape|esc|delete)\s+(?:on|now|once|please)$", r"\1", s, flags=re.I)
    if not s:
        return None

    low = s.lower()
    px, py = pointer_xy
    ts = time.monotonic() if now is None else now
    mod = _primary_mod(platform)

    # Repeat last scroll within the rolling window.
    if low in {"again", "more", "keep scrolling"} and state is not None:
        if state.last_scroll_dy != 0 and (ts - state.last_scroll_ts) <= REPEAT_WINDOW_SECONDS:
            return ActionNode(
                verb="wheel",
                args={"x": px, "y": py, "dx": 0, "dy": state.last_scroll_dy},
                raw=f"wheel {px} {py} 0 {state.last_scroll_dy}",
                line_index=0,
            )
        return None

    if low in {"a little more", "scroll a bit more"} and state is not None:
        if state.last_scroll_dy != 0 and (ts - state.last_scroll_ts) <= REPEAT_WINDOW_SECONDS:
            half = int(state.last_scroll_dy / 2) or (1 if state.last_scroll_dy > 0 else -1)
            return ActionNode(
                verb="wheel",
                args={"x": px, "y": py, "dx": 0, "dy": half},
                raw=f"wheel {px} {py} 0 {half}",
                line_index=0,
            )
        return None

    if (m := _SCROLL_RE.match(s)) is not None:
        direction = m.group(1).lower()
        steps = max(1, min(30, int(m.group(2)) if m.group(2) else DEFAULT_SCROLL_STEPS))
        dy = steps * SCROLL_STEP_PX * (1 if direction == "down" else -1)
        if state is not None:
            state.last_scroll_ts = ts
            state.last_scroll_dy = dy
        return ActionNode(
            verb="wheel",
            args={"x": px, "y": py, "dx": 0, "dy": dy},
            raw=f"wheel {px} {py} 0 {dy}",
            line_index=0,
        )

    if (m := _PAGE_SCROLL_RE.match(s)) is not None:
        key = "pgdn" if m.group(1).lower() == "down" else "pgup"
        return ActionNode(verb="chord", args={"keys": [key]}, raw=f"chord {key}", line_index=0)

    if (m := _CLICK_RE.match(s)) is not None:
        kind = (m.group(1) or "").lower()
        button = "secondary" if kind == "right" else "primary"
        count = 2 if kind == "double" else 1
        raw = f"pointer_tap {px} {py} {button}" + (f" x{count}" if count > 1 else "")
        return ActionNode(
            verb="pointer_tap",
            args={"x": px, "y": py, "button": button, "count": count},
            raw=raw,
            line_index=0,
        )

    # Global safe editing / view shortcuts.
    global_map: dict[str, list[str]] = {
        "undo": [mod, "z"],
        "redo": [mod, "y"],
        "copy": [mod, "c"],
        "paste": [mod, "v"],
        "cut": [mod, "x"],
        "select all": [mod, "a"],
        "backspace": ["backspace"],
        "press backspace": ["backspace"],
        "enter": ["enter"],
        "press enter": ["enter"],
        "hit enter": ["enter"],
        "escape": ["esc"],
        "press escape": ["esc"],
        "esc": ["esc"],
        "delete": ["delete"],
        "press delete": ["delete"],
        "zoom in": [mod, "="],
        "zoom out": [mod, "-"],
        "next tab": ["ctrl", "tab"],
        "previous tab": ["ctrl", "shift", "tab"],
        "open new tab": [mod, "t"],
    }
    if low in global_map:
        keys = global_map[low]
        return ActionNode(verb="chord", args={"keys": keys}, raw=f"chord {'+'.join(keys)}", line_index=0)

    # Browser-scoped shortcuts: fall through to LLM in non-browser apps.
    browser_map: dict[str, list[str]] = {
        "new tab": [mod, "t"],
        "reload": [mod, "r"],
        "refresh": [mod, "r"],
        "find": [mod, "f"],
        "go back": ["cmd", "["] if platform == Platform.MACOS else ["alt", "left"],
        "go forward": ["cmd", "]"] if platform == Platform.MACOS else ["alt", "right"],
    }
    if low in browser_map and is_known_browser(active_app):
        keys = browser_map[low]
        return ActionNode(verb="chord", args={"keys": keys}, raw=f"chord {'+'.join(keys)}", line_index=0)

    if (m := _TYPE_RE.match(s)) is not None:
        body = m.group(1).strip()
        if len(body) >= 2 and body[0] == body[-1] and body[0] in {'"', "'"}:
            body = body[1:-1]
        elif _MULTI_CLAUSE.search(body):
            return None
        return ActionNode(verb="input", args={"text": body}, raw=f"input {_quote(body)}", line_index=0)

    if (m := _OPEN_RE.match(s)) is not None:
        raw_target = m.group(1).strip()
        if _MULTI_CLAUSE.search(raw_target) or len(raw_target) > 120:
            return None
        target = raw_target if _DOMAIN_RE.match(raw_target) else _clean_app_phrase(raw_target)
        if not target or target.lower() in {"it", "this", "that", "there", "here", "one", "them", "action", "tab"}:
            return None
        if _DOMAIN_RE.match(target):
            target = f"https://{target}"
        elif target.lower() not in _KNOWN_APP_WORDS and len(target.split()) > 2:
            # Long unknown phrases (often noisy STT) should go to the AI planner instead of failing launch.
            return None
        return ActionNode(verb="launch", args={"text": target}, raw=f"launch {_quote(target)}", line_index=0)

    if (m := _CLOSE_RE.match(s)) is not None:
        raw_target = m.group(1).strip()
        if _MULTI_CLAUSE.search(raw_target) or "." in raw_target or len(raw_target) > 80:
            return None
        target = _clean_app_phrase(raw_target)
        if not target or target.lower() in {"action", "this", "it"}:
            return None
        return ActionNode(verb="close_app", args={"text": target}, raw=f"close_app {_quote(target)}", line_index=0)

    # Zero-LLM window size controls (instant, avoids consuming LLM rate limit).
    if _MINIMIZE_RE.match(s) is not None:
        keys = ["cmd", "m"] if platform == Platform.MACOS else ["win", "down"]
        return ActionNode(verb="chord", args={"keys": keys}, raw=f"chord {'+'.join(keys)}", line_index=0)

    if _MAXIMIZE_RE.match(s) is not None:
        keys = ["ctrl", "cmd", "f"] if platform == Platform.MACOS else ["win", "up"]
        return ActionNode(verb="chord", args={"keys": keys}, raw=f"chord {'+'.join(keys)}", line_index=0)

    if _RESTORE_RE.match(s) is not None:
        keys = ["ctrl", "cmd", "f"] if platform == Platform.MACOS else ["win", "down"]
        return ActionNode(verb="chord", args={"keys": keys}, raw=f"chord {'+'.join(keys)}", line_index=0)

    return None
