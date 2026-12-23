"""Privacy-first opt-in failure telemetry & strict PII redaction (default OFF)."""

from __future__ import annotations

import json
import platform
import re
import sys
import time
from pathlib import Path
from typing import Any

from .vault import CONFIG_DIR, load_config, save_config

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_WIN_USER_PATH_RE = re.compile(r"(?i)[a-z]:\\users\\[^\\/\s\"']+")
_API_KEY_RE = re.compile(r"\b(?:sk|gsk|qb|AIza|xoxb|ghp)[_-][A-Za-z0-9_-]{12,}\b")
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._-]{12,}")

TELEMETRY_LOG = CONFIG_DIR / "telemetry_queue.jsonl"


def redact_text(text: str) -> str:
    """Strip emails, Windows user paths, API keys, and bearer tokens before any report leaves the PC."""
    out = _EMAIL_RE.sub("[EMAIL]", text)
    out = _WIN_USER_PATH_RE.sub(r"C:\\Users\\[USER]", out)
    out = _API_KEY_RE.sub("[API_KEY]", out)
    out = _BEARER_RE.sub("Bearer [TOKEN]", out)
    return out


def is_telemetry_enabled(config_path: Path | None = None) -> bool:
    """Telemetry is strictly opt-in and OFF by default."""
    cfg = load_config(config_path)
    return bool(cfg.get("telemetry_opt_in", False))


def set_telemetry_enabled(enabled: bool, config_path: Path | None = None) -> None:
    cfg = load_config(config_path)
    cfg["telemetry_opt_in"] = bool(enabled)
    save_config(cfg, config_path)


def build_telemetry_event(
    *,
    status: str,
    error_code: str = "",
    action_verb: str = "",
    app_exe: str = "",
    stt_ms: float = 0.0,
    uia_ms: float = 0.0,
    llm_ms: float = 0.0,
    total_ms: float = 0.0,
    stt_avg_logprob: float | None = None,
    stt_no_speech_prob: float | None = None,
    policy_decision: str = "",
    policy_reason: str = "",
    implicit_retry: bool = False,
    app_version: str = "0.1.0-alpha",
) -> dict[str, Any]:
    """Build a strictly anonymous event payload (NO transcripts, NO screenshots, NO window titles)."""
    return {
        "ts": round(time.time(), 2),
        "app_version": app_version,
        "windows_build": platform.version(),
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "status": status,
        "error_code": redact_text(error_code)[:80],
        "action_verb": action_verb[:32],
        "app_exe": app_exe[:64],
        "timings_ms": {
            "stt": round(stt_ms, 1),
            "uia": round(uia_ms, 1),
            "llm": round(llm_ms, 1),
            "total": round(total_ms, 1),
        },
        "stt_confidence": {
            "avg_logprob": round(stt_avg_logprob, 3) if stt_avg_logprob is not None else None,
            "no_speech_prob": round(stt_no_speech_prob, 3) if stt_no_speech_prob is not None else None,
        },
        "policy": {
            "decision": policy_decision[:24],
            "reason": redact_text(policy_reason)[:100],
        },
        "implicit_retry": bool(implicit_retry),
    }


def enqueue_telemetry_event(event: dict[str, Any], *, queue_path: Path | None = None, config_path: Path | None = None) -> bool:
    """Append event locally ONLY if the user opted in to telemetry."""
    if not is_telemetry_enabled(config_path):
        return False
    target = queue_path or TELEMETRY_LOG
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")
    return True


def build_redacted_last_failure_report(events_path: Path) -> dict[str, Any] | None:
    """Read the last failed event from local voice_events.jsonl and redact all PII before display/send."""
    if not events_path.exists():
        return None
    try:
        lines = [ln.strip() for ln in events_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except OSError:
        return None
    for raw in reversed(lines):
        try:
            item = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if int(item.get("rc", 0)) != 0:
            return {
                "ts": item.get("ts"),
                "rc": item.get("rc"),
                "rms": item.get("rms"),
                "heard_redacted": redact_text(str(item.get("heard", "")))[:160],
                "reply_redacted": redact_text(str(item.get("reply", "")))[:160],
            }
    return None


def build_github_issue_url(
    report: dict[str, Any],
    *,
    repo: str = "shivamkumarsingh98/Product-real-time-desktop-automation-tool",
) -> str:
    """Build a prefilled redacted GitHub Issue URL (no server required; user reviews & submits)."""
    from urllib.parse import quote

    title = quote(f"DeskPilot Alpha Failure Report (rc={report.get('rc', 1)})")
    safe_body_dict = {
        "os": platform.platform(),
        "rc": report.get("rc"),
        "rms": report.get("rms"),
        "note": "Transcripts and window titles omitted by default for privacy.",
    }
    body_text = "### DeskPilot Redacted Failure Report\n```json\n" + json.dumps(safe_body_dict, indent=2) + "\n```\n"
    return f"https://github.com/{repo}/issues/new?title={title}&body={quote(body_text)}"
