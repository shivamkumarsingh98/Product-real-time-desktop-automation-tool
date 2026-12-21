"""Tamper-evident SHA-256 hash-chained audit logger with automatic secret redaction."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from .clocks import redact_secrets

GENESIS_HASH = "0" * 64


def _entry_digest(prev_hash: str, record_body: dict[str, Any]) -> str:
    canonical = json.dumps(record_body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256((prev_hash + "\n" + canonical).encode("utf-8")).hexdigest()


class AuditLogger:
    """Append-only redacted audit trail where each line commits to the previous hash."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._prev_hash = self._load_tail_hash()

    def _load_tail_hash(self) -> str:
        if not self._path.exists():
            return GENESIS_HASH
        last = ""
        for line in self._path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                last = line
        if not last:
            return GENESIS_HASH
        try:
            return str(json.loads(last)["entry_hash"])
        except Exception:
            return GENESIS_HASH

    def record(self, event: str, *, actor: str, summary: str, outcome: str) -> str:
        body: dict[str, Any] = {
            "ts": round(time.time(), 3),
            "event": event,
            "actor": redact_secrets(actor),
            "summary": redact_secrets(summary),
            "outcome": outcome,
        }
        digest = _entry_digest(self._prev_hash, body)
        envelope = {"prev_hash": self._prev_hash, **body, "entry_hash": digest}
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(envelope, sort_keys=True, separators=(",", ":")) + "\n")
        self._prev_hash = digest
        return digest


def verify_audit_chain(path: Path) -> bool:
    """Verify integrity of every hash link in an audit JSONL file."""
    if not path.exists():
        return True
    prev = GENESIS_HASH
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            return False
        if data.get("prev_hash") != prev:
            return False
        body = {k: data[k] for k in ("ts", "event", "actor", "summary", "outcome")}
        expected = _entry_digest(prev, body)
        if data.get("entry_hash") != expected:
            return False
        prev = expected
    return True
