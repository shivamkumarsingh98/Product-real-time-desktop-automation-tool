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
ObserveFn = Callable[[], tuple[bytes | None, list[dict[str, Any]], tuple[int, int]]]
ReplyFn = Callable[[str], Awaitable[None]]


@dataclass
class RunReport:
    status: str  # completed | stopped | stuck | max_turns | timeout | error
    summary: str = ""
    turns: int = 0
    executed: int = 0
    blocked: int = 0
    denied: int = 0
    blocked_reasons: list[str] = field(default_factory=list)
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
        reply_fn: ReplyFn | None = None,
    ) -> None:
        self._provider = provider
        self._settings = settings
        self._platform = platform
        self._mode = mode
        self._dispatch_fn = dispatch_fn
        self._approval_fn = approval_fn
        self._verifier = verifier
        self._stop_event = stop_event or asyncio.Event()
        self._reply_fn = reply_fn

    async def run(
        self,
        goal: str,
        *,
        elements: list[dict[str, Any]],
        frame_jpeg: bytes | None = None,
        frame_size: tuple[int, int] = (1920, 1080),
        history_notes: str = "",
        app_notes: str = "",
        observe_fn: ObserveFn | None = None,
    ) -> RunReport:
        report = RunReport(status="max_turns")
        started = time.monotonic()
        consecutive_refused_turns = 0
        turn_feedback_log: list[str] = []
        last_turn_signature: tuple[str, ...] | None = None
        repeat_count = 0
        last_tapped_element: int | None = None

        for turn in range(1, self._settings.max_turns + 1):
            if self._stop_event.is_set():
                report.status = "stopped"
                report.summary = "stopped by emergency or user cancel"
                return report
            if (time.monotonic() - started) > self._settings.max_session_seconds:
                report.status = "timeout"
                report.summary = "session time budget exceeded"
                return report

            # Refresh frame and elements on every turn when a live observer is provided.
            if observe_fn is not None:
                cur_frame, cur_elements, cur_size = observe_fn()
            else:
                cur_frame, cur_elements, cur_size = frame_jpeg, elements, frame_size

            safe_elements = [el for el in cur_elements if not el.get("is_password")]
            elem_index = {int(el["id"]): el for el in safe_elements if "id" in el}

            fenced_parts: list[str] = []
            if history_notes:
                fenced_parts.append(fence_untrusted("history", history_notes))
            if app_notes:
                fenced_parts.append(fence_untrusted("app_notes", app_notes))
            if turn_feedback_log:
                fenced_parts.append(fence_untrusted("previous_actions", "\n".join(turn_feedback_log[-12:])))
            fenced_context = "\n".join(fenced_parts)

            report.turns = turn
            req = PlannerRequest(
                goal=goal,
                platform=self._platform.value,
                mode=self._mode.value,
                frame_jpeg=cur_frame,
                elements=safe_elements,
                fenced_context=fenced_context,
                turn_index=turn,
            )
            parser = ActionStreamParser(
                mode=self._mode,
                elements=elem_index if elem_index else None,
                frame_size=cur_size,
                grid=CoordinateGrid.PIXELS,
            )
            dedup = RetryDedupGuard()
            turn_executed = 0
            turn_failed = 0
            turn_refused = 0
            turn_commands: list[str] = []
            turn_replied = False
            completed_msg: str | None = None

            queue: asyncio.Queue[ActionNode | ParseRejection | None] = asyncio.Queue()
            producer_error: list[Exception] = []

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
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    producer_error.append(exc)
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
                        report.blocked_reasons.append(f"parse:{item.reason}")
                        continue
                    if item.verb == "complete":
                        completed_msg = str(item.args.get("text", "done"))
                        continue
                    if item.verb == "reply":
                        msg_text = str(item.args.get("text", "")).strip()
                        if msg_text:
                            turn_replied = True
                            if self._reply_fn is not None:
                                await self._reply_fn(msg_text)
                        continue
                    if item.verb == "memo":
                        continue

                    target_el = elem_index.get(int(item.args["element_id"])) if "element_id" in item.args else None
                    # Check even if caller omitted password flag from elem_index.
                    if target_el is None and "element_id" in item.args:
                        raw_match = next(
                            (e for e in cur_elements if int(e.get("id", -1)) == int(item.args["element_id"])), None
                        )
                        if raw_match and raw_match.get("is_password"):
                            turn_refused += 1
                            report.blocked += 1
                            turn_feedback_log.append(f"turn {turn}: BLOCKED {item.raw} (secure field)")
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
                        elements=safe_elements,
                        confirmations_enabled=self._settings.require_confirmations,
                        risk_scorer=scorer,
                    )
                    if verdict.decision == Decision.BLOCK:
                        turn_refused += 1
                        report.blocked += 1
                        report.blocked_reasons.append(f"{item.verb}:{verdict.reason}")
                        turn_feedback_log.append(f"turn {turn}: BLOCKED {item.raw} ({verdict.reason})")
                        continue
                    if verdict.decision == Decision.CONFIRM:
                        approved = await self._approval_fn(f"appr-{uuid.uuid4().hex[:8]}", item, verdict)
                        if not approved:
                            turn_refused += 1
                            report.denied += 1
                            turn_feedback_log.append(f"turn {turn}: DENIED {item.raw}")
                            continue

                    # Duplicate-tap guard: never blindly tap the exact same element twice in a row (e.g. double photo).
                    if item.verb == "tap" and "element_id" in item.args:
                        eid = int(item.args["element_id"])
                        if last_tapped_element == eid and turn > 1:
                            turn_refused += 1
                            turn_commands.append(item.raw)
                            turn_feedback_log.append(f"turn {turn}: SKIPPED duplicate tap @{eid}")
                            continue
                        last_tapped_element = eid
                    else:
                        last_tapped_element = None

                    action_id = f"act-{uuid.uuid4().hex[:8]}"
                    t_done = time.monotonic()
                    simulate = self._mode == ExecutionMode.SIMULATE
                    ack = await self._dispatch_fn(action_id, item, simulate)
                    t_disp = time.monotonic()
                    report.executed += 1
                    turn_executed += 1
                    turn_commands.append(item.raw)
                    ok = bool(ack.get("ok", True))
                    detail = str(ack.get("detail", ""))
                    turn_feedback_log.append(
                        f"turn {turn}: {'OK' if ok else 'FAILED'} {item.raw}" + (f" ({detail})" if detail else "")
                    )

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
                    if not ok:
                        turn_failed += 1
                        turn_refused += 1
            finally:
                if not producer_task.done():
                    producer_task.cancel()
                    try:
                        await producer_task
                    except asyncio.CancelledError:
                        pass

            if producer_error:
                err_msg = str(producer_error[0])
                report.status = "error"
                report.summary = err_msg
                report.error = err_msg
                return report

            if completed_msg is not None:
                # Never report fake "completed" if nothing executed and actions were denied or blocked.
                if report.executed == 0 and report.denied > 0 and report.blocked == 0:
                    report.status = "denied"
                    report.summary = "action was denied by user; nothing was executed"
                    return report
                if report.executed == 0 and report.blocked > 0:
                    report.status = "blocked"
                    report.summary = "action was blocked by safety policy; nothing was executed"
                    return report
                if report.executed == 0 and turn_replied:
                    report.status = "needs_input"
                    report.summary = completed_msg or "waiting for user choice"
                    return report
                report.status = "completed"
                report.summary = completed_msg
                return report

            if turn_commands:
                sig = tuple(turn_commands)
                if sig == last_turn_signature:
                    repeat_count += 1
                    if repeat_count >= 1:
                        report.status = "stuck"
                        report.summary = "planner repeated identical commands without completing"
                        return report
                else:
                    last_turn_signature = sig
                    repeat_count = 0

            no_progress = (turn_executed == 0 and turn_refused > 0) or (turn_executed > 0 and turn_failed == turn_executed)
            if no_progress:
                consecutive_refused_turns += 1
                if consecutive_refused_turns >= self._settings.max_consecutive_refusals:
                    report.status = "stuck"
                    report.summary = "every action in consecutive turns was refused or failed"
                    return report
            else:
                consecutive_refused_turns = 0

        return report
