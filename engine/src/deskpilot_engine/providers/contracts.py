"""Zero-SDK streaming provider contracts and offline scripted demo adapter."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class StreamChunk:
    """Positioned text delta supporting safe deduplication across retries."""

    text: str
    offset: int
    attempt: int = 0


@dataclass(frozen=True)
class ProviderTiming:
    request_sent_t: float | None = None
    headers_rcvd_t: float | None = None
    first_token_t: float | None = None


@dataclass(frozen=True)
class PlannerRequest:
    """Input snapshot handed to a planner provider for a single turn."""

    goal: str
    platform: str
    mode: str
    frame_jpeg: bytes | None
    elements: Sequence[dict[str, Any]]
    fenced_context: str = ""
    turn_index: int = 0
    max_tokens: int = 600


@runtime_checkable
class ModelProvider(Protocol):
    """Streaming text provider interface implemented without heavy vendor SDKs."""

    name: str
    timing: ProviderTiming

    def stream_turn(self, request: PlannerRequest) -> AsyncIterator[StreamChunk]: ...


class RetryDedupGuard:
    """Prevents executing already-emitted prefix text when a provider retries."""

    def __init__(self) -> None:
        self._attempt = -1
        self._seen_len = 0

    def accept(self, chunk: StreamChunk) -> str:
        if chunk.attempt > self._attempt:
            self._attempt = chunk.attempt
            # Preserve max already-dispatched prefix offset only within the same attempt;
            # on a retry attempt, skip characters up to the previously seen length.
            new_text_start = self._seen_len
            chunk_end = chunk.offset + len(chunk.text)
            if chunk_end <= new_text_start:
                return ""
            slice_from = max(0, new_text_start - chunk.offset)
            self._seen_len = max(self._seen_len, chunk_end)
            return chunk.text[slice_from:]
        if chunk.attempt < self._attempt:
            return ""
        chunk_end = chunk.offset + len(chunk.text)
        if chunk_end <= self._seen_len:
            return ""
        slice_from = max(0, self._seen_len - chunk.offset)
        self._seen_len = chunk_end
        return chunk.text[slice_from:]


def parse_sse_text_delta(line: str) -> str | None:
    """Extract text content from one OpenAI-compatible Server-Sent Events line."""
    stripped = line.strip()
    if not stripped.startswith("data:"):
        return None
    body = stripped[5:].strip()
    if not body or body == "[DONE]":
        return None
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return None
    # Supports both Chat Completions delta and Responses output_text delta shapes.
    if isinstance(payload.get("delta"), str):
        return payload["delta"]
    choices = payload.get("choices")
    if isinstance(choices, list) and choices:
        delta = choices[0].get("delta") if isinstance(choices[0], dict) else None
        if isinstance(delta, dict) and isinstance(delta.get("content"), str):
            return delta["content"]
    return None


@dataclass
class ScriptedDemoProvider:
    """Deterministic offline provider for dry-run demos, CI, and E2E tests."""

    name: str = "demo:scripted"
    scripted_lines: list[str] = field(default_factory=list)
    chunk_size: int = 8
    timing: ProviderTiming = field(default_factory=ProviderTiming)

    async def stream_turn(self, request: PlannerRequest) -> AsyncIterator[StreamChunk]:
        sent = time.monotonic()
        headers = time.monotonic()
        lines = self.scripted_lines or self._default_script(request)
        full_text = "\n".join(lines) + "\n"
        first_tok: float | None = None
        offset = 0
        for i in range(0, len(full_text), max(1, self.chunk_size)):
            part = full_text[i : i + max(1, self.chunk_size)]
            if first_tok is None:
                first_tok = time.monotonic()
                self.timing = ProviderTiming(request_sent_t=sent, headers_rcvd_t=headers, first_token_t=first_tok)
            yield StreamChunk(text=part, offset=offset, attempt=0)
            offset += len(part)

    def _default_script(self, request: PlannerRequest) -> list[str]:
        search_id: int | None = None
        button_id: int | None = None
        for el in request.elements:
            if el.get("is_password") is True:
                continue
            role = str(el.get("role", "")).lower()
            name = str(el.get("name", "")).lower()
            if search_id is None and role in {"searchfield", "textfield", "edit"} and "search" in name:
                search_id = int(el["id"])
            if button_id is None and role == "button" and "search" in name:
                button_id = int(el["id"])
        if search_id is not None and button_id is not None:
            return [
                f'fill @{search_id} "{request.goal}"',
                f"tap @{button_id}",
                f'complete "Searched for {request.goal}"',
            ]
        return [f'complete "Previewed goal: {request.goal}"']
