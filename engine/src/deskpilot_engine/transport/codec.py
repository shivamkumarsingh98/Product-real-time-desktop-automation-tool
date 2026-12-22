"""Wire envelope validation and 16-byte binary media frame codec (v1)."""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from enum import IntEnum, IntFlag
from typing import Any

BINARY_HEADER = struct.Struct(">BBHIQ")
BINARY_HEADER_SIZE = BINARY_HEADER.size  # 16 bytes
PROTOCOL_VERSION = 1
MAX_PAYLOAD_BYTES = 16 * 1024 * 1024  # 16 MiB

ALLOWED_OPS: frozenset[str] = frozenset(
    {
        "session.open",
        "session.ready",
        "session.mode",
        "session.close",
        "runtime.state",
        "runtime.elements",
        "runtime.consent",
        "user.prompt",
        "user.voice_end",
        "action.dispatch",
        "action.ack",
        "action.reject",
        "approval.ask",
        "approval.answer",
        "overlay.status",
        "overlay.draw",
        "overlay.clear",
        "workflow.register",
        "workflow.candidate",
        "job.status",
        "emergency.stop",
        "protocol.error",
    }
)

_ENVELOPE_KEYS = frozenset({"op", "seq", "sid", "ts_ms", "payload"})
_MODES = frozenset({"simulate", "silent", "control", "coach"})
_SCOPES = frozenset({"display", "app_only"})
_PLATFORMS = frozenset({"windows", "macos", "linux"})
_ACTION_VERBS = frozenset(
    {
        "tap",
        "fill",
        "select",
        "pointer_move",
        "pointer_tap",
        "pointer_drag",
        "wheel",
        "input",
        "chord",
        "key_hold",
        "key_up",
        "pause",
        "launch",
        "close_app",
        "zoom_region",
        "capture_copy",
    }
)
_STOP_REASONS = frozenset({"double_escape", "user_takeover", "hook_lost", "user_button"})
_REJECT_CODES = frozenset(
    {
        "mode_forbidden",
        "element_stale",
        "secure_field",
        "scope_violation",
        "invalid_args",
        "emergency_active",
        "os_denied",
    }
)


def _validate_bounds(value: Any, label: str) -> None:
    if not isinstance(value, list) or len(value) != 4:
        raise ProtocolError(f"{label} bounds must be a 4-number array")
    for idx, num in enumerate(value):
        if type(num) not in (int, float):
            raise ProtocolError(f"{label} bounds[{idx}] must be numeric")
        if idx >= 2 and num < 0:
            raise ProtocolError(f"{label} bounds[{idx}] must be >= 0")


def _validate_element_item(item: Any) -> None:
    if not isinstance(item, dict):
        raise ProtocolError("element item must be an object")
    _require_exact_keys(
        item,
        {"id", "role", "bounds", "enabled", "focused"},
        {"name", "placeholder", "tooltip", "dialog_context"},
        "ElementItem",
    )
    el_id = item["id"]
    if type(el_id) is not int or not (1 <= el_id <= 100_000):
        raise ProtocolError("ElementItem.id must be 1..100000")
    if not isinstance(item["role"], str) or not (1 <= len(item["role"]) <= 64):
        raise ProtocolError("ElementItem.role must be 1..64 chars")
    if not isinstance(item["enabled"], bool) or not isinstance(item["focused"], bool):
        raise ProtocolError("ElementItem enabled/focused must be bool")
    _validate_bounds(item["bounds"], "ElementItem")


class MediaKind(IntEnum):
    FRAME_JPEG = 1
    AUDIO_PCM16_MONO = 2
    CROP_JPEG = 3


class MediaFlags(IntFlag):
    NONE = 0
    APP_ONLY_MASKED = 1 << 0
    HEARTBEAT = 1 << 1
    SPEECH_ACTIVE = 1 << 2


_KNOWN_FLAG_MASK = int(MediaFlags.APP_ONLY_MASKED | MediaFlags.HEARTBEAT | MediaFlags.SPEECH_ACTIVE)


class ProtocolError(ValueError):
    """Raised when a text envelope or binary frame violates v1 contract rules."""


@dataclass(frozen=True)
class BinaryFrame:
    kind: MediaKind
    flags: MediaFlags
    capture_ts_us: int
    payload: bytes


def encode_media_frame(
    kind: MediaKind,
    payload: bytes,
    capture_ts_us: int,
    flags: MediaFlags = MediaFlags.NONE,
) -> bytes:
    """Serialize a validated binary media message with the 16-byte header."""
    if not isinstance(payload, (bytes, bytearray)):
        raise ProtocolError("payload must be bytes")
    size = len(payload)
    if size > MAX_PAYLOAD_BYTES:
        raise ProtocolError(f"payload exceeds max size ({MAX_PAYLOAD_BYTES} bytes)")
    if capture_ts_us < 0:
        raise ProtocolError("capture_ts_us must be non-negative")
    flag_bits = int(flags)
    if flag_bits & ~_KNOWN_FLAG_MASK:
        raise ProtocolError("reserved flag bits must be zero in v1")
    header = BINARY_HEADER.pack(PROTOCOL_VERSION, int(kind), flag_bits, size, capture_ts_us)
    return header + bytes(payload)


def decode_media_frame(raw: bytes) -> BinaryFrame:
    """Parse and strictly validate a binary media frame."""
    if len(raw) < BINARY_HEADER_SIZE:
        raise ProtocolError("frame shorter than 16-byte header")
    version, kind_val, flag_bits, length, capture_ts_us = BINARY_HEADER.unpack_from(raw, 0)
    if version != PROTOCOL_VERSION:
        raise ProtocolError(f"unsupported binary frame version: {version}")
    if flag_bits & ~_KNOWN_FLAG_MASK:
        raise ProtocolError(f"unknown media flags set: {flag_bits:#x}")
    if length > MAX_PAYLOAD_BYTES:
        raise ProtocolError(f"declared payload length exceeds limit: {length}")
    if len(raw) != BINARY_HEADER_SIZE + length:
        raise ProtocolError("frame length mismatch against header")
    try:
        kind = MediaKind(kind_val)
    except ValueError as exc:
        raise ProtocolError(f"unknown media kind: {kind_val}") from exc
    return BinaryFrame(
        kind=kind,
        flags=MediaFlags(flag_bits),
        capture_ts_us=capture_ts_us,
        payload=raw[BINARY_HEADER_SIZE:],
    )


@dataclass(frozen=True)
class Envelope:
    op: str
    seq: int
    sid: str
    ts_ms: float
    payload: dict[str, Any]

    def to_json(self) -> str:
        return json.dumps(
            {
                "op": self.op,
                "seq": self.seq,
                "sid": self.sid,
                "ts_ms": self.ts_ms,
                "payload": self.payload,
            },
            separators=(",", ":"),
        )


def _require_hex64(value: Any, field_name: str) -> None:
    if not isinstance(value, str) or len(value) != 64:
        raise ProtocolError(f"{field_name} must be a 64-char hex string")
    try:
        int(value, 16)
    except ValueError as exc:
        raise ProtocolError(f"{field_name} must be valid hexadecimal") from exc


def _require_exact_keys(data: dict[str, Any], required: set[str], optional: set[str], label: str) -> None:
    keys = set(data.keys())
    missing = required - keys
    extra = keys - (required | optional)
    if missing:
        raise ProtocolError(f"{label} missing required fields: {sorted(missing)}")
    if extra:
        raise ProtocolError(f"{label} contains unknown fields: {sorted(extra)}")


def _validate_payload(op: str, payload: dict[str, Any]) -> None:
    if op == "session.open":
        _require_exact_keys(
            payload,
            {"platform", "mode", "scope", "capabilities", "client_nonce", "client_proof"},
            {"target_app", "target_pid"},
            op,
        )
        if payload["platform"] not in _PLATFORMS:
            raise ProtocolError("invalid platform")
        if payload["mode"] not in _MODES:
            raise ProtocolError("invalid mode")
        if payload["scope"] not in _SCOPES:
            raise ProtocolError("invalid scope")
        if not isinstance(payload["capabilities"], list) or not all(
            isinstance(c, str) for c in payload["capabilities"]
        ):
            raise ProtocolError("capabilities must be a list of strings")
        nonce = payload["client_nonce"]
        if not isinstance(nonce, str) or not (16 <= len(nonce) <= 128):
            raise ProtocolError("client_nonce must be 16..128 characters")
        _require_hex64(payload["client_proof"], "client_proof")
        return

    if op == "session.ready":
        _require_exact_keys(
            payload,
            {"mode", "scope", "engine_proof", "egress_services", "workflows_enabled"},
            {"needs_vision"},
            op,
        )
        if payload["mode"] not in _MODES or payload["scope"] not in _SCOPES:
            raise ProtocolError("invalid mode or scope in session.ready")
        _require_hex64(payload["engine_proof"], "engine_proof")
        if not isinstance(payload["workflows_enabled"], bool):
            raise ProtocolError("workflows_enabled must be bool")
        if "needs_vision" in payload and not isinstance(payload["needs_vision"], bool):
            raise ProtocolError("needs_vision must be bool")
        return

    if op == "user.prompt":
        _require_exact_keys(payload, {"text", "source"}, {"workflow_only", "pointer_xy"}, op)
        if not isinstance(payload["text"], str) or not (1 <= len(payload["text"]) <= 4000):
            raise ProtocolError("prompt text must be 1..4000 chars")
        if payload["source"] not in {"typed", "voice", "workflow"}:
            raise ProtocolError("invalid prompt source")
        if "pointer_xy" in payload:
            pxy = payload["pointer_xy"]
            if not isinstance(pxy, list) or len(pxy) != 2 or not all(type(v) in (int, float) for v in pxy):
                raise ProtocolError("pointer_xy must be a 2-number array")
        return

    if op == "action.dispatch":
        _require_exact_keys(payload, {"action_id", "verb", "args", "simulate"}, {"snapshot_id"}, op)
        if not isinstance(payload["action_id"], str) or not payload["action_id"]:
            raise ProtocolError("action_id required")
        if payload["verb"] not in _ACTION_VERBS:
            raise ProtocolError(f"unknown action verb: {payload['verb']}")
        if not isinstance(payload["args"], dict):
            raise ProtocolError("args must be an object")
        if not isinstance(payload["simulate"], bool):
            raise ProtocolError("simulate must be bool")
        return

    if op == "emergency.stop":
        _require_exact_keys(payload, {"reason", "released_inputs"}, set(), op)
        if payload["reason"] not in _STOP_REASONS:
            raise ProtocolError("invalid emergency stop reason")
        if not isinstance(payload["released_inputs"], list) or not all(
            isinstance(x, str) for x in payload["released_inputs"]
        ):
            raise ProtocolError("released_inputs must be string list")
        return

    if op == "session.mode":
        _require_exact_keys(payload, {"mode"}, set(), op)
        if payload["mode"] not in _MODES:
            raise ProtocolError("invalid mode in session.mode")
        return

    if op == "runtime.elements":
        _require_exact_keys(payload, {"snapshot_id", "frame_width", "frame_height", "elements"}, set(), op)
        if not isinstance(payload["snapshot_id"], str) or not payload["snapshot_id"]:
            raise ProtocolError("snapshot_id required")
        if type(payload["frame_width"]) is not int or payload["frame_width"] < 1:
            raise ProtocolError("frame_width must be >= 1")
        if type(payload["frame_height"]) is not int or payload["frame_height"] < 1:
            raise ProtocolError("frame_height must be >= 1")
        if not isinstance(payload["elements"], list):
            raise ProtocolError("elements must be a list")
        for el in payload["elements"]:
            _validate_element_item(el)
        return

    if op == "action.ack":
        _require_exact_keys(payload, {"action_id", "ok", "elapsed_ms"}, {"detail"}, op)
        if not isinstance(payload["action_id"], str) or not payload["action_id"]:
            raise ProtocolError("action_id required")
        if not isinstance(payload["ok"], bool):
            raise ProtocolError("ok must be bool")
        if type(payload["elapsed_ms"]) not in (int, float) or payload["elapsed_ms"] < 0:
            raise ProtocolError("elapsed_ms must be >= 0")
        if "detail" in payload and (not isinstance(payload["detail"], str) or len(payload["detail"]) > 500):
            raise ProtocolError("detail must be <= 500 chars")
        return

    if op == "action.reject":
        _require_exact_keys(payload, {"action_id", "code", "reason"}, set(), op)
        if not isinstance(payload["action_id"], str) or not payload["action_id"]:
            raise ProtocolError("action_id required")
        if payload["code"] not in _REJECT_CODES:
            raise ProtocolError(f"invalid reject code: {payload['code']}")
        if not isinstance(payload["reason"], str) or len(payload["reason"]) > 500:
            raise ProtocolError("reason must be <= 500 chars")
        return

    if op == "approval.ask":
        _require_exact_keys(payload, {"approval_id", "summary", "reason", "timeout_s"}, {"target_bounds"}, op)
        if not isinstance(payload["approval_id"], str) or not payload["approval_id"]:
            raise ProtocolError("approval_id required")
        if not isinstance(payload["summary"], str) or not (1 <= len(payload["summary"]) <= 300):
            raise ProtocolError("summary must be 1..300 chars")
        if not isinstance(payload["reason"], str) or not (1 <= len(payload["reason"]) <= 300):
            raise ProtocolError("reason must be 1..300 chars")
        if type(payload["timeout_s"]) is not int or not (5 <= payload["timeout_s"] <= 120):
            raise ProtocolError("timeout_s must be integer 5..120")
        if payload.get("target_bounds") is not None:
            _validate_bounds(payload["target_bounds"], "ApprovalAsk")
        return

    if op == "approval.answer":
        _require_exact_keys(payload, {"approval_id", "approved"}, set(), op)
        if not isinstance(payload["approval_id"], str) or not payload["approval_id"]:
            raise ProtocolError("approval_id required")
        if not isinstance(payload["approved"], bool):
            raise ProtocolError("approved must be bool")
        return


def parse_envelope(raw: str | dict[str, Any]) -> Envelope:
    """Validate a JSON string or dict against DeskPilot wire-v1 envelope rules."""
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProtocolError(f"invalid JSON envelope: {exc.msg}") from exc
    elif isinstance(raw, dict):
        data = raw
    else:
        raise ProtocolError("envelope must be JSON string or object")

    if not isinstance(data, dict):
        raise ProtocolError("envelope root must be a JSON object")
    keys = set(data.keys())
    if keys != _ENVELOPE_KEYS:
        missing = _ENVELOPE_KEYS - keys
        extra = keys - _ENVELOPE_KEYS
        raise ProtocolError(f"envelope keys mismatch (missing={sorted(missing)}, extra={sorted(extra)})")

    op = data["op"]
    seq = data["seq"]
    sid = data["sid"]
    ts_ms = data["ts_ms"]
    payload = data["payload"]

    if not isinstance(op, str) or op not in ALLOWED_OPS:
        raise ProtocolError(f"unknown op: {op!r}")
    if type(seq) is not int or seq < 0:
        raise ProtocolError("seq must be a non-negative integer")
    if not isinstance(sid, str) or not (1 <= len(sid) <= 128):
        raise ProtocolError("sid must be 1..128 chars")
    if type(ts_ms) not in (int, float) or ts_ms < 0:
        raise ProtocolError("ts_ms must be a non-negative number")
    if not isinstance(payload, dict):
        raise ProtocolError("payload must be an object")

    _validate_payload(op, payload)
    return Envelope(op=op, seq=seq, sid=sid, ts_ms=float(ts_ms), payload=payload)
