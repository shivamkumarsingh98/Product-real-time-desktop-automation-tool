"""Incremental line-oriented action DSL parser (DeskPilot DSL v1)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ..config import CoordinateGrid, ExecutionMode

MAX_INPUT_CHARS = 2000
MAX_LABEL_CHARS = 120
MAX_PAUSE_MS = 10_000
MAX_ELEMENT_ID = 100_000

ELEMENT_VERBS = frozenset({"tap", "fill", "select"})
POINTER_VERBS = frozenset({"pointer_move", "pointer_tap", "pointer_drag", "wheel"})
KEY_VERBS = frozenset({"input", "chord", "key_hold", "key_up"})
SYSTEM_VERBS = frozenset({"pause", "launch", "close_app", "zoom_region", "capture_copy", "ground"})
COACH_VERBS = frozenset({"marker", "ring", "link", "shade", "box", "ellipse", "step_badge", "card", "wipe"})
META_VERBS = frozenset({"reply", "complete", "memo"})
MUTATING_VERBS = ELEMENT_VERBS | POINTER_VERBS | KEY_VERBS | frozenset({"launch", "close_app", "capture_copy"})
COACH_ALLOWED = COACH_VERBS | META_VERBS | frozenset({"pause", "zoom_region"})

_KEY_ALIASES: dict[str, str] = {
    "control": "ctrl",
    "return": "enter",
    "escape": "esc",
    "option": "alt",
    "command": "cmd",
    "windows": "win",
    "del": "delete",
    "pageup": "pgup",
    "pagedown": "pgdn",
}
_NAMED_KEYS = frozenset(
    {
        "ctrl",
        "shift",
        "alt",
        "meta",
        "cmd",
        "win",
        "super",
        "enter",
        "esc",
        "tab",
        "space",
        "backspace",
        "delete",
        "home",
        "end",
        "pgup",
        "pgdn",
        "up",
        "down",
        "left",
        "right",
        *{f"f{i}" for i in range(1, 13)},
        "=",
        "-",
        "[",
        "]",
    }
)
_BUTTONS = frozenset({"primary", "secondary", "middle"})

_LEADING_DECOR = re.compile(r"^\s*(?:[-*]\s+|\d+[.)]\s+|`+)?")
_QUOTED_RE = re.compile(r'^"((?:\\.|[^"\\])*)"(.*)$', re.S)
_ELEMENT_RE = re.compile(r"^@(\d{1,6})(?:\s+(.*))?$", re.S)
_INT_RE = re.compile(r"^-?\d+$")
_SMART_QUOTES = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'"})


@dataclass(frozen=True)
class ActionNode:
    verb: str
    args: dict[str, Any]
    raw: str
    line_index: int


@dataclass(frozen=True)
class ParseRejection:
    raw: str
    reason: str
    line_index: int


def _unescape(body: str) -> str:
    """Unescape only standard quotes/newlines while preserving Windows paths like C:\\Users\\me."""
    out: list[str] = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            if nxt in {'"', "\\"}:
                out.append(nxt)
                i += 2
                continue
            if nxt in {"n", "t", "r"}:
                # Preserve Windows path segments like \new or \temp (preceded by ':' or letter\word).
                prev = out[-1] if out else ""
                if prev.isalnum() or prev == ":":
                    out.append(ch)
                    i += 1
                    continue
                out.append({"n": "\n", "t": "\t", "r": "\r"}[nxt])
                i += 2
                continue
            # Keep literal backslash for unknown escapes (e.g. \Users, \Windows).
            out.append(ch)
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _split_quoted(rest: str) -> tuple[str, str] | None:
    m = _QUOTED_RE.match(rest.strip())
    if not m:
        return None
    return _unescape(m.group(1)), m.group(2).strip()


def _normalize_key(raw_key: str) -> str | None:
    key = raw_key.strip().lower()
    key = _KEY_ALIASES.get(key, key)
    if key in _NAMED_KEYS:
        return key
    if len(key) == 1 and key.isprintable() and not key.isspace():
        return key
    return None


def _scale_coord(value: int, frame_size: int, grid: CoordinateGrid) -> int:
    if grid == CoordinateGrid.NORM_1000:
        if not (0 <= value <= 1000):
            raise ValueError("norm1000 coordinate must be in 0..1000")
        return round(value * frame_size / 1000)
    return value


def _parse_ints(tokens: list[str], count: int) -> list[int] | None:
    if len(tokens) < count:
        return None
    vals: list[int] = []
    for tok in tokens[:count]:
        clean = tok.rstrip(",")
        if not _INT_RE.match(clean):
            return None
        vals.append(int(clean))
    return vals


def parse_action_line(
    raw_line: str,
    *,
    line_index: int = 0,
    mode: ExecutionMode = ExecutionMode.SIMULATE,
    elements: dict[int, dict[str, Any]] | None = None,
    frame_size: tuple[int, int] = (1920, 1080),
    grid: CoordinateGrid = CoordinateGrid.PIXELS,
) -> ActionNode | ParseRejection | None:
    """Parse one complete DSL line. Returns None for blank/prose lines."""
    cleaned = _LEADING_DECOR.sub("", raw_line.translate(_SMART_QUOTES)).strip().rstrip("`").strip()
    if not cleaned or cleaned.startswith("```"):
        return None

    parts = cleaned.split(None, 1)
    verb = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""

    known = ELEMENT_VERBS | POINTER_VERBS | KEY_VERBS | SYSTEM_VERBS | COACH_VERBS | META_VERBS
    if verb not in known:
        return None

    if mode == ExecutionMode.COACH and verb not in COACH_ALLOWED:
        return ParseRejection(raw=cleaned, reason=f"verb '{verb}' is forbidden in coach mode", line_index=line_index)

    width, height = frame_size
    elem_map = elements or {}

    if verb in ELEMENT_VERBS:
        m = _ELEMENT_RE.match(rest)
        if not m:
            return ParseRejection(raw=cleaned, reason="expected @id element handle", line_index=line_index)
        el_id = int(m.group(1))
        if el_id < 1 or el_id > MAX_ELEMENT_ID:
            return ParseRejection(raw=cleaned, reason="element id out of bounds", line_index=line_index)
        if elements is not None and el_id not in elem_map:
            return ParseRejection(raw=cleaned, reason=f"element @{el_id} not in current snapshot", line_index=line_index)
        tail = (m.group(2) or "").strip()
        if verb == "fill":
            q = _split_quoted(tail)
            if q is None or q[1]:
                return ParseRejection(raw=cleaned, reason="fill requires quoted text", line_index=line_index)
            if len(q[0]) > MAX_INPUT_CHARS:
                return ParseRejection(raw=cleaned, reason="input exceeds max length", line_index=line_index)
            return ActionNode(verb=verb, args={"element_id": el_id, "text": q[0]}, raw=cleaned, line_index=line_index)
        if tail:
            return ParseRejection(raw=cleaned, reason=f"unexpected arguments after @{el_id}", line_index=line_index)
        return ActionNode(verb=verb, args={"element_id": el_id}, raw=cleaned, line_index=line_index)

    if verb in POINTER_VERBS:
        toks = rest.replace(",", " ").split()
        try:
            if verb == "pointer_move":
                nums = _parse_ints(toks, 2)
                if nums is None or len(toks) != 2:
                    return ParseRejection(raw=cleaned, reason="pointer_move requires X Y", line_index=line_index)
                x = _scale_coord(nums[0], width, grid)
                y = _scale_coord(nums[1], height, grid)
                return ActionNode(verb=verb, args={"x": x, "y": y}, raw=cleaned, line_index=line_index)
            if verb == "pointer_tap":
                nums = _parse_ints(toks, 2)
                if nums is None:
                    return ParseRejection(raw=cleaned, reason="pointer_tap requires X Y", line_index=line_index)
                x = _scale_coord(nums[0], width, grid)
                y = _scale_coord(nums[1], height, grid)
                button = "primary"
                count = 1
                for extra in toks[2:]:
                    low = extra.lower()
                    if low in _BUTTONS:
                        button = low
                    elif low.startswith("x") and low[1:].isdigit():
                        count = max(1, min(3, int(low[1:])))
                    else:
                        return ParseRejection(raw=cleaned, reason=f"invalid pointer_tap flag: {extra}", line_index=line_index)
                return ActionNode(
                    verb=verb, args={"x": x, "y": y, "button": button, "count": count}, raw=cleaned, line_index=line_index
                )
            if verb == "pointer_drag":
                nums = _parse_ints(toks, 4)
                if nums is None or len(toks) != 4:
                    return ParseRejection(raw=cleaned, reason="pointer_drag requires X1 Y1 X2 Y2", line_index=line_index)
                return ActionNode(
                    verb=verb,
                    args={
                        "x1": _scale_coord(nums[0], width, grid),
                        "y1": _scale_coord(nums[1], height, grid),
                        "x2": _scale_coord(nums[2], width, grid),
                        "y2": _scale_coord(nums[3], height, grid),
                    },
                    raw=cleaned,
                    line_index=line_index,
                )
            if verb == "wheel":
                nums = _parse_ints(toks, 4)
                if nums is None or len(toks) != 4:
                    return ParseRejection(raw=cleaned, reason="wheel requires X Y DX DY", line_index=line_index)
                return ActionNode(
                    verb=verb,
                    args={
                        "x": _scale_coord(nums[0], width, grid),
                        "y": _scale_coord(nums[1], height, grid),
                        "dx": nums[2],
                        "dy": nums[3],
                    },
                    raw=cleaned,
                    line_index=line_index,
                )
        except ValueError as exc:
            return ParseRejection(raw=cleaned, reason=str(exc), line_index=line_index)

    if verb == "input":
        q = _split_quoted(rest)
        if q is None or q[1]:
            return ParseRejection(raw=cleaned, reason="input requires a single quoted string", line_index=line_index)
        if len(q[0]) > MAX_INPUT_CHARS:
            return ParseRejection(raw=cleaned, reason="input exceeds max length", line_index=line_index)
        return ActionNode(verb=verb, args={"text": q[0]}, raw=cleaned, line_index=line_index)

    if verb == "chord":
        if not rest or " " in rest:
            return ParseRejection(raw=cleaned, reason="chord requires key[+key]", line_index=line_index)
        keys: list[str] = []
        for part in rest.split("+"):
            norm = _normalize_key(part)
            if norm is None:
                return ParseRejection(raw=cleaned, reason=f"unknown key token: {part}", line_index=line_index)
            keys.append(norm)
        return ActionNode(verb=verb, args={"keys": keys}, raw=cleaned, line_index=line_index)

    if verb in {"key_hold", "key_up"}:
        norm = _normalize_key(rest)
        if norm is None:
            return ParseRejection(raw=cleaned, reason=f"unknown key token: {rest}", line_index=line_index)
        return ActionNode(verb=verb, args={"key": norm}, raw=cleaned, line_index=line_index)

    if verb == "pause":
        if not _INT_RE.match(rest):
            return ParseRejection(raw=cleaned, reason="pause requires integer milliseconds", line_index=line_index)
        ms = int(rest)
        if ms < 0 or ms > MAX_PAUSE_MS:
            return ParseRejection(raw=cleaned, reason=f"pause must be 0..{MAX_PAUSE_MS} ms", line_index=line_index)
        return ActionNode(verb=verb, args={"ms": ms}, raw=cleaned, line_index=line_index)

    if verb in {"launch", "close_app", "ground", "reply", "complete", "memo", "card"}:
        q = _split_quoted(rest)
        if q is None or q[1]:
            return ParseRejection(raw=cleaned, reason=f"{verb} requires quoted string", line_index=line_index)
        return ActionNode(verb=verb, args={"text": q[0]}, raw=cleaned, line_index=line_index)

    if verb in {"zoom_region", "capture_copy", "shade", "link"}:
        toks = rest.replace(",", " ").split()
        nums = _parse_ints(toks, 4)
        if nums is None or len(toks) != 4:
            return ParseRejection(raw=cleaned, reason=f"{verb} requires 4 integers", line_index=line_index)
        return ActionNode(
            verb=verb, args={"v1": nums[0], "v2": nums[1], "v3": nums[2], "v4": nums[3]}, raw=cleaned, line_index=line_index
        )

    if verb == "wipe":
        return ActionNode(verb=verb, args={}, raw=cleaned, line_index=line_index)

    if verb == "ring":
        toks = rest.replace(",", " ").split()
        nums = _parse_ints(toks, 3)
        if nums is None or len(toks) != 3 or nums[2] <= 0:
            return ParseRejection(raw=cleaned, reason="ring requires X Y R (R > 0)", line_index=line_index)
        return ActionNode(verb=verb, args={"x": nums[0], "y": nums[1], "r": nums[2]}, raw=cleaned, line_index=line_index)

    if verb == "marker":
        m = _ELEMENT_RE.match(rest)
        if m:
            el_id = int(m.group(1))
            tail = (m.group(2) or "").strip()
            label = ""
            if tail:
                q = _split_quoted(tail)
                if q is None or q[1] or len(q[0]) > MAX_LABEL_CHARS:
                    return ParseRejection(raw=cleaned, reason="invalid marker label", line_index=line_index)
                label = q[0]
            return ActionNode(verb=verb, args={"element_id": el_id, "label": label}, raw=cleaned, line_index=line_index)
        toks = rest.replace(",", " ").split()
        nums = _parse_ints(toks, 2)
        if nums is None:
            return ParseRejection(raw=cleaned, reason="marker requires @id or X Y", line_index=line_index)
        # Preserve optional quoted label after X Y.
        label_match = re.match(r"^-?\d+[,\s]+-?\d+(?:\s+(.*))?$", rest)
        label = ""
        if label_match and label_match.group(1):
            q = _split_quoted(label_match.group(1))
            if q is None or q[1] or len(q[0]) > MAX_LABEL_CHARS:
                return ParseRejection(raw=cleaned, reason="invalid marker label", line_index=line_index)
            label = q[0]
        return ActionNode(verb=verb, args={"x": nums[0], "y": nums[1], "label": label}, raw=cleaned, line_index=line_index)

    if verb == "ellipse":
        toks = rest.replace(",", " ").split()
        nums = _parse_ints(toks, 4)
        if nums is None or len(toks) != 4 or nums[2] <= 0 or nums[3] <= 0:
            return ParseRejection(raw=cleaned, reason="ellipse requires X Y W H (W,H > 0)", line_index=line_index)
        return ActionNode(
            verb=verb, args={"x": nums[0], "y": nums[1], "w": nums[2], "h": nums[3]}, raw=cleaned, line_index=line_index
        )

    if verb == "box":
        m_box = re.match(r"^(-?\d+)[,\s]+(-?\d+)[,\s]+(-?\d+)[,\s]+(-?\d+)(?:\s+(.*))?$", rest)
        if not m_box:
            return ParseRejection(raw=cleaned, reason="box requires X Y W H [\"label\"]", line_index=line_index)
        x, y, w, h = (int(m_box.group(i)) for i in range(1, 5))
        if w <= 0 or h <= 0:
            return ParseRejection(raw=cleaned, reason="box dimensions must be > 0", line_index=line_index)
        label = ""
        if m_box.group(5):
            q = _split_quoted(m_box.group(5))
            if q is None or q[1] or len(q[0]) > MAX_LABEL_CHARS:
                return ParseRejection(raw=cleaned, reason="invalid box label", line_index=line_index)
            label = q[0]
        return ActionNode(
            verb=verb, args={"x": x, "y": y, "w": w, "h": h, "label": label}, raw=cleaned, line_index=line_index
        )

    if verb == "step_badge":
        m_step = re.match(r"^(\d+)\s+(.*)$", rest, re.S)
        if not m_step:
            return ParseRejection(raw=cleaned, reason="step_badge requires N (@id | X Y) [\"label\"]", line_index=line_index)
        step_num = int(m_step.group(1))
        if step_num < 1 or step_num > 99:
            return ParseRejection(raw=cleaned, reason="step_badge number must be 1..99", line_index=line_index)
        body = m_step.group(2).strip()
        m_el = _ELEMENT_RE.match(body)
        if m_el:
            el_id = int(m_el.group(1))
            label = ""
            tail = (m_el.group(2) or "").strip()
            if tail:
                q = _split_quoted(tail)
                if q is None or q[1] or len(q[0]) > MAX_LABEL_CHARS:
                    return ParseRejection(raw=cleaned, reason="invalid step_badge label", line_index=line_index)
                label = q[0]
            return ActionNode(
                verb=verb,
                args={"step": step_num, "element_id": el_id, "label": label},
                raw=cleaned,
                line_index=line_index,
            )
        m_xy = re.match(r"^(-?\d+)[,\s]+(-?\d+)(?:\s+(.*))?$", body)
        if not m_xy:
            return ParseRejection(raw=cleaned, reason="step_badge requires @id or X Y target", line_index=line_index)
        label = ""
        if m_xy.group(3):
            q = _split_quoted(m_xy.group(3))
            if q is None or q[1] or len(q[0]) > MAX_LABEL_CHARS:
                return ParseRejection(raw=cleaned, reason="invalid step_badge label", line_index=line_index)
            label = q[0]
        return ActionNode(
            verb=verb,
            args={"step": step_num, "x": int(m_xy.group(1)), "y": int(m_xy.group(2)), "label": label},
            raw=cleaned,
            line_index=line_index,
        )

    return ParseRejection(raw=cleaned, reason=f"unhandled verb '{verb}'", line_index=line_index)


class ActionStreamParser:
    """Buffers streamed LLM text chunks and yields parsed actions line-by-line."""

    def __init__(
        self,
        *,
        mode: ExecutionMode = ExecutionMode.SIMULATE,
        elements: dict[int, dict[str, Any]] | None = None,
        frame_size: tuple[int, int] = (1920, 1080),
        grid: CoordinateGrid = CoordinateGrid.PIXELS,
    ) -> None:
        self._mode = mode
        self._elements = elements
        self._frame_size = frame_size
        self._grid = grid
        self._buffer = ""
        self._line_index = 0

    def feed(self, delta: str) -> list[ActionNode | ParseRejection]:
        self._buffer += delta
        results: list[ActionNode | ParseRejection] = []
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            parsed = parse_action_line(
                line,
                line_index=self._line_index,
                mode=self._mode,
                elements=self._elements,
                frame_size=self._frame_size,
                grid=self._grid,
            )
            self._line_index += 1
            if parsed is not None:
                results.append(parsed)
        return results

    def flush(self) -> list[ActionNode | ParseRejection]:
        if not self._buffer:
            return []
        line = self._buffer
        self._buffer = ""
        parsed = parse_action_line(
            line,
            line_index=self._line_index,
            mode=self._mode,
            elements=self._elements,
            frame_size=self._frame_size,
            grid=self._grid,
        )
        self._line_index += 1
        return [parsed] if parsed is not None else []
