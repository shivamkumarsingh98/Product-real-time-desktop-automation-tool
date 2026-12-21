"""Six-stage monotonic latency clocks and secret redaction."""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bghp_[0-9A-Za-z]{20,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{16,}\b", re.I),
)


def redact_secrets(text: str) -> str:
    """Scrub common API key and bearer token shapes from logs or errors."""
    out = text
    for rx in _SECRET_PATTERNS:
        out = rx.sub("[REDACTED]", out)
    return out


def _diff_ms(start: float | None, end: float | None) -> float | None:
    if start is None or end is None:
        return None
    return round((end - start) * 1000.0, 2)


@dataclass
class ActionTrace:
    """Monotonic timestamps (seconds) for the six latency stages of one action."""

    turn: int
    action_id: str
    command: str
    t_capture: float | None = None
    t_request_sent: float | None = None
    t_headers_rcvd: float | None = None
    t_line_first_tok: float | None = None
    t_line_done: float | None = None
    t_dispatched: float | None = None
    t_frame_changed: float | None = None
    t_next_request: float | None = None

    def stages_ms(self) -> dict[str, float | None]:
        return {
            "t_obs": _diff_ms(self.t_capture, self.t_request_sent),
            "t_net": _diff_ms(self.t_request_sent, self.t_headers_rcvd),
            "t_inf": _diff_ms(self.t_headers_rcvd, self.t_line_first_tok),
            "t_act": _diff_ms(self.t_line_done, self.t_dispatched),
            "t_app": _diff_ms(self.t_dispatched, self.t_frame_changed),
            "t_loop": _diff_ms(self.t_frame_changed, self.t_next_request),
        }

    def to_jsonl_record(self) -> str:
        payload = asdict(self)
        payload["command"] = redact_secrets(self.command)
        payload["stages_ms"] = self.stages_ms()
        payload["logged_at"] = time.time()
        return json.dumps(payload, separators=(",", ":"))


def append_trace(path: Path, trace: ActionTrace) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(trace.to_jsonl_record() + "\n")
