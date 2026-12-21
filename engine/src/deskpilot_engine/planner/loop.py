"""Streaming turn-based planner loop with inline safety gating and telemetry."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from ..config import CoordinateGrid, EngineSettings, ExecutionMode, Platform
from ..dsl import ActionNode, ActionStreamParser, ParseRejection
from ..policy import Decision, PolicyResult, evaluate_action, fence_untrusted
from ..providers import ModelProvider, PlannerRequest, RetryDedupGuard
from ..telemetry import ActionTrace
from ..verifier import FastVerifier

DispatchFn = Callable[[str, ActionNode, bool], Awaitable[dict[str, Any]]]
ApprovalFn = Callable[[str, ActionNode, PolicyResult], Awaitable[bool]]


@dataclass
class RunReport:
    status: str  # completed | stopped | stuck | max_turns | timeout | error
    summary: str = ""
    turns: int = 0
    executed: int = 0
    blocked: int = 0
    denied: int = 0
    traces: list[ActionTrace] = field(default_factory=list)
    error: str | None = None


class PlannerLoop:
    """Executes streamed DSL commands line-by-line while the provider still writes."""

    def __init__(
        self,
        *,
        provider: ModelProvider,
        settings: EngineSettings,
        platform: Platform,
        mode: ExecutionMode,
        dispatch_fn: DispatchFn,
        approval_fn: ApprovalFn,
        verifier: FastVerifier | None = None,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        self._provider = provider
        self._settings = settings
        self._platform = platform
        self._mode = mode
        self._dispatch_fn = dispatch_fn
        self._approval_fn = approval_fn
        self._verifier = verifier
        self._stop_event = stop_event or asyncio.Event()

    async def run(
        self,
        goal: str,
        *,
        elements: list[dict[str, Any]],
        frame_jpeg: bytes | None = None,
        frame_size: tuple[int, int] = (1920, 1080),
        history_notes: str = "",
        app_notes: str = "",
    ) -> RunReport:
        report = RunReport(status="max_turns")
        started = time.monotonic()
        consecutive_refused_turns = 0
        # Exclude password/secure elements before sending context to any provider.
        safe_elements = [el for el in elements if not el.get("is_password")]
        elem_index = {int(el["id"]): el for el in safe_elements if "id" in el}

        fenced_parts: list[str] = []
        if history_notes:
            fenced_parts.append(fence_untrusted("history", history_notes))
        if app_notes:
            fenced_parts.append(fence_untrusted("app_notes", app_notes))
        fenced_context = "\n".join(fenced_parts)

        for turn in range(1, self._settings.max_turns + 1):
            if self._stop_event.is_set():
                report.status = "stopped"
                report.summary = "stopped by emergency or user cancel"
                return report
            if (time.monotonic() - started) > self._settings.max_session_seconds:
                report.status = "timeout"
                report.summary = "session time budget exceeded"
                return report

            report.turns = turn
            req = PlannerRequest(
                goal=goal,
                platform=self._platform.value,
                mode=self._mode.value,
                frame_jpeg=frame_jpeg,
                elements=safe_elements,
                fenced_context=fenced_context,
                turn_index=turn,
            )
            parser = ActionStreamParser(
                mode=self._mode,
                elements=elem_index if elem_index else None,
                frame_size=frame_size,
                grid=CoordinateGrid.PIXELS,
            )
            dedup = RetryDedupGuard()
            turn_executed = 0
            turn_refused = 0
            completed_msg: str | None = None

            queue: asyncio.Queue[ActionNode | ParseRejection | None] = asyncio.Queue()

            async def _producer() -> None:
                try:
                    async for chunk in self._provider.stream_turn(req):
                        if self._stop_event.is_set():
                            break
                        accepted = dedup.accept(chunk)
                        if not accepted:
                            continue
                        for item in parser.feed(accepted):
                            await queue.put(item)
                    if not self._stop_event.is_set():
                        for item in parser.flush():
                            await queue.put(item)
                finally:
                    await queue.put(None)

            producer_task = asyncio.create_task(_producer())
            try:
                while True:
                    item = await queue.get()
                    if item is None:
                        break
                    if self._stop_event.is_set():
                        report.status = "stopped"
                        report.summary = "stopped mid-stream"
                        return report
                    if isinstance(item, ParseRejection):
                        turn_refused += 1
                        report.blocked += 1
                        continue
                    if item.verb == "complete":
                        completed_msg = str(item.args.get("text", "done"))
                        continue
                    if item.verb in {"reply", "memo"}:
                        continue

                    target_el = elem_index.get(int(item.args["element_id"])) if "element_id" in item.args else None
                    # Check even if caller omitted password flag from elem_index.
                    if target_el is None and "element_id" in item.args:
                        raw_match = next(
                            (e for e in elements if int(e.get("id", -1)) == int(item.args["element_id"])), None
                        )
                        if raw_match and raw_match.get("is_password"):
                            turn_refused += 1
                            report.blocked += 1
                            continue

                    scorer = None
                    if self._verifier is not None:
                        v = self._verifier
                        scorer = lambda a, e, _v=v: _v.score_risk(a, e)  # noqa: E731

                    verdict = evaluate_action(
                        item,
                        mode=self._mode,
                        platform=self._platform,
                        target_element=target_el,
                        confirmations_enabled=self._settings.require_confirmations,
                        risk_scorer=scorer,
                    )
                    if verdict.decision == Decision.BLOCK:
                        turn_refused += 1
                        report.blocked += 1
                        continue
                    if verdict.decision == Decision.CONFIRM:
                        approved = await self._approval_fn(f"appr-{uuid.uuid4().hex[:8]}", item, verdict)
                        if not approved:
                            turn_refused += 1
                            report.denied += 1
                            continue

                    action_id = f"act-{uuid.uuid4().hex[:8]}"
                    t_done = time.monotonic()
                    simulate = self._mode == ExecutionMode.SIMULATE
                    ack = await self._dispatch_fn(action_id, item, simulate)
                    t_disp = time.monotonic()
                    report.executed += 1
                    turn_executed += 1

                    trace = ActionTrace(
                        turn=turn,
                        action_id=action_id,
                        command=item.raw,
                        t_request_sent=self._provider.timing.request_sent_t,
                        t_headers_rcvd=self._provider.timing.headers_rcvd_t,
                        t_line_first_tok=self._provider.timing.first_token_t,
                        t_line_done=t_done,
                        t_dispatched=t_disp,
                    )
                    report.traces.append(trace)
                    if not ack.get("ok", True):
                        turn_refused += 1
            finally:
                if not producer_task.done():
                    producer_task.cancel()
                    try:
                        await producer_task
                    except asyncio.CancelledError:
                        pass

            if completed_msg is not None:
                report.status = "completed"
                report.summary = completed_msg
                return report

            if turn_executed == 0 and turn_refused > 0:
                consecutive_refused_turns += 1
                if consecutive_refused_turns >= self._settings.max_consecutive_refusals:
                    report.status = "stuck"
                    report.summary = "every action in consecutive turns was refused"
                    return report
            else:
                consecutive_refused_turns = 0

        return report
