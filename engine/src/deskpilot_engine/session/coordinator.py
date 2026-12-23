"""Authenticated WebSocket session coordinator connecting all Engine subsystems end-to-end.

Wired subsystems:
- Mutual HMAC-SHA256 authentication & strict wire-v1 validation
- OrgPolicy (IT floor: provider allowlist, local-only, blocked apps, control mode, confirmations)
- ConsentLedger (blocks hosted frames until user accepts active cloud vendors)
- AuditLogger (tamper-evident SHA-256 hash-chained redacted trail)
- AppProfileStore (scoped untrusted per-app notes)
- SavedWorkflow replay (`run <name>`) with seamless planner fallback
- Runtime `session.mode` switching (idle only)
- Fast zero-LLM router -> concurrent streaming PlannerLoop + rolling history fencing
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from ..app_profiles import AppProfileStore
from ..config import CaptureScope, EngineSettings, ExecutionMode, Platform
from ..dsl import ActionNode
from ..planner import PlannerLoop
from ..policy import Decision, EgressDeniedError, OrgPolicy, PolicyResult, enforce_egress_policy, evaluate_action
from ..providers import ModelProvider, ScriptedDemoProvider
from ..router import RouterState, route_instant
from ..router.fuzzy_resolver import normalize_command
from ..telemetry import AuditLogger
from ..transport import (
    Envelope,
    MediaKind,
    ProtocolError,
    WebSocketPeer,
    decode_media_frame,
    engine_proof,
    parse_envelope,
    verify_client_proof,
)
from ..verifier import FastVerifier, OfflineHeuristicVerifier
from ..workflows import SavedWorkflow, parse_workflow_trigger, resolve_workflow_step
from .consent import ConsentLedger
from .conversation_state import ConversationState


class SessionCoordinator:
    """Manages one verified DeskPilot desktop runtime session."""

    def __init__(
        self,
        *,
        owner_token: str,
        settings: EngineSettings | None = None,
        provider: ModelProvider | None = None,
        verifier: FastVerifier | None = None,
        org_policy: OrgPolicy | None = None,
        consent_ledger: ConsentLedger | None = None,
        audit_logger: AuditLogger | None = None,
        app_profiles: AppProfileStore | None = None,
        workflows: dict[str, SavedWorkflow] | None = None,
    ) -> None:
        self._owner_token = owner_token
        self._settings = settings or EngineSettings()
        self._provider = provider or ScriptedDemoProvider()
        self._verifier = verifier or OfflineHeuristicVerifier()
        self._org_policy = org_policy or OrgPolicy(
            allowed_providers=self._settings.allowed_providers,
            force_local_only=self._settings.local_only,
            force_confirmations=self._settings.require_confirmations,
        )
        self._consent_ledger = consent_ledger
        self._audit = audit_logger
        self._app_profiles = app_profiles or AppProfileStore()
        self._workflows: dict[str, SavedWorkflow] = {k.lower(): v for k, v in (workflows or {}).items()}
        self._router_state = RouterState()
        self._seen_nonces: set[str] = set()

    def _hosted_services(self) -> list[str]:
        decision = enforce_egress_policy(
            planner_spec=self._provider.name,
            allowed_vendors_or_specs=self._org_policy.allowed_providers,
            local_only=self._org_policy.force_local_only,
        )
        return list(decision.hosted_services)

    def _log_audit(self, event: str, summary: str, outcome: str) -> None:
        if self._audit is not None:
            self._audit.record(event, actor="session", summary=summary, outcome=outcome)

    async def handle_peer(self, peer: WebSocketPeer) -> None:
        sid = f"sess-{uuid.uuid4().hex[:12]}"
        seq = 0
        authenticated = False
        platform = Platform.WINDOWS
        mode = self._settings.default_mode
        scope = self._settings.default_scope
        target_app: str | None = None
        effective_confirmations = self._settings.require_confirmations
        latest_frame: bytes | None = None
        latest_elements: list[dict[str, Any]] = []
        frame_size = (1920, 1080)
        history_entries: list[str] = []
        conv_state = ConversationState()
        pending_acks: dict[str, asyncio.Future[dict[str, Any]]] = {}
        pending_approvals: dict[str, asyncio.Future[bool]] = {}
        stop_event = asyncio.Event()
        active_task: asyncio.Task[None] | None = None

        async def send_op(op: str, payload: dict[str, Any]) -> None:
            nonlocal seq
            seq += 1
            env = Envelope(op=op, seq=seq, sid=sid, ts_ms=time.time() * 1000.0, payload=payload)
            await peer.send_text(env.to_json())

        async def dispatch_action(action_id: str, node: ActionNode, simulate: bool) -> dict[str, Any]:
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[dict[str, Any]] = loop.create_future()
            pending_acks[action_id] = fut
            await send_op(
                "action.dispatch",
                {
                    "action_id": action_id,
                    "verb": node.verb,
                    "args": node.args,
                    "simulate": simulate,
                },
            )
            try:
                res = await asyncio.wait_for(fut, timeout=10.0)
                self._log_audit("action.dispatch", node.raw, "ok" if res.get("ok") else "fail")
                return res
            except asyncio.TimeoutError:
                self._log_audit("action.dispatch", node.raw, "timeout")
                return {"ok": False, "detail": "action ack timed out"}
            finally:
                pending_acks.pop(action_id, None)

        async def ask_approval(approval_id: str, node: ActionNode, result: PolicyResult) -> bool:
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[bool] = loop.create_future()
            pending_approvals[approval_id] = fut
            await send_op(
                "approval.ask",
                {
                    "approval_id": approval_id,
                    "summary": node.raw[:300],
                    "reason": result.reason[:300],
                    "timeout_s": 30,
                    "target_bounds": None,
                },
            )
            try:
                approved = await asyncio.wait_for(fut, timeout=30.0)
                self._log_audit("approval", node.raw, "approved" if approved else "denied")
                return approved
            except asyncio.TimeoutError:
                self._log_audit("approval", node.raw, "timeout")
                return False
            finally:
                pending_approvals.pop(approval_id, None)

        async def send_reply(message: str) -> None:
            conv_state.record_assistant(message)
            await send_op("overlay.status", {"text": message[:300]})

        async def run_prompt(
            text: str,
            *,
            workflow_only: bool = False,
            pointer_xy: tuple[int, int] | None = None,
        ) -> None:
            stop_event.clear()

            # 0. Check saved deterministic workflows (`run <name>`).
            wf_name = parse_workflow_trigger(text)
            if wf_name is not None:
                wf = self._workflows.get(wf_name)
                if wf is None:
                    if workflow_only:
                        await send_op("job.status", {"status": "error", "summary": f"workflow '{wf_name}' not found"})
                        return
                else:
                    prompt_args = text.strip().split()
                    resolved_all: list[ActionNode] = []
                    for step in wf.steps:
                        node = resolve_workflow_step(step, elements=latest_elements, prompt_args=prompt_args)
                        if node is None:
                            resolved_all = []
                            break
                        resolved_all.append(node)
                    if resolved_all:
                        executed = 0
                        for node in resolved_all:
                            el = (
                                next((e for e in latest_elements if int(e["id"]) == int(node.args["element_id"])), None)
                                if "element_id" in node.args
                                else None
                            )
                            verdict = evaluate_action(
                                node,
                                mode=mode,
                                platform=platform,
                                target_element=el,
                                confirmations_enabled=effective_confirmations,
                            )
                            if verdict.decision == Decision.BLOCK:
                                await send_op("job.status", {"status": "blocked", "summary": verdict.reason})
                                return
                            if verdict.decision == Decision.CONFIRM:
                                if not await ask_approval(f"appr-{uuid.uuid4().hex[:8]}", node, verdict):
                                    await send_op("job.status", {"status": "denied", "summary": "workflow step denied"})
                                    return
                            ack = await dispatch_action(
                                f"act-{uuid.uuid4().hex[:8]}", node, mode == ExecutionMode.SIMULATE
                            )
                            if not ack.get("ok", True):
                                await send_op("job.status", {"status": "error", "summary": "workflow step failed"})
                                return
                            executed += 1
                        history_entries.append(f"workflow '{wf_name}': completed ({executed} steps)")
                        await send_op(
                            "job.status",
                            {"status": "completed", "summary": f"workflow:{wf_name}", "executed": executed},
                        )
                        return

            # 1. Zero-LLM fast router path with fuzzy/phonetic STT normalization (H6).
            fuzzy = normalize_command(text)
            routed_text = fuzzy.text if fuzzy is not None and fuzzy.score >= 0.78 else text
            instant = route_instant(
                routed_text,
                platform=platform,
                pointer_xy=pointer_xy if pointer_xy is not None else (960, 540),
                active_app=target_app,
                state=self._router_state,
            )
            if instant is not None:
                verdict = evaluate_action(
                    instant,
                    mode=mode,
                    platform=platform,
                    confirmations_enabled=effective_confirmations,
                )
                if verdict.decision == Decision.BLOCK:
                    await send_op("job.status", {"status": "blocked", "summary": verdict.reason})
                    return
                if verdict.decision == Decision.CONFIRM:
                    approved = await ask_approval(f"appr-{uuid.uuid4().hex[:8]}", instant, verdict)
                    if not approved:
                        await send_op("job.status", {"status": "denied", "summary": "user declined action"})
                        return
                ack = await dispatch_action(f"act-{uuid.uuid4().hex[:8]}", instant, mode == ExecutionMode.SIMULATE)
                ok = bool(ack.get("ok", True))
                status = "completed" if ok else "error"
                detail = str(ack.get("detail", "")).strip()
                summary = f"instant: {instant.raw}" if ok or not detail else f"instant: {instant.raw} ({detail})"
                history_entries.append(f"instant '{instant.raw}': {status}")
                await send_op("job.status", {"status": status, "summary": summary})
                return

            # 2. Enforce consent before transmitting to any hosted planner.
            hosted = self._hosted_services()
            if hosted and self._consent_ledger is not None and not self._consent_ledger.is_cleared(hosted):
                missing = self._consent_ledger.missing_approvals(hosted)
                self._log_audit("egress.consent", f"missing={missing}", "blocked")
                await send_op("job.status", {"status": "consent_required", "summary": f"accept services: {missing}"})
                return

            # 3. Streaming dual-model planner loop with fenced history & per-app notes.
            run_settings = EngineSettings(
                host=self._settings.host,
                port=self._settings.port,
                default_mode=mode,
                default_scope=scope,
                max_turns=self._settings.max_turns,
                max_session_seconds=self._settings.max_session_seconds,
                max_consecutive_refusals=self._settings.max_consecutive_refusals,
                require_confirmations=effective_confirmations,
                allowed_providers=self._org_policy.allowed_providers,
                local_only=self._org_policy.force_local_only,
            )
            planner = PlannerLoop(
                provider=self._provider,
                settings=run_settings,
                platform=platform,
                mode=mode,
                dispatch_fn=dispatch_action,
                approval_fn=ask_approval,
                verifier=self._verifier,
                stop_event=stop_event,
                reply_fn=send_reply,
            )
            conv_state.record_user(text)
            combined_history = "\n".join(filter(None, [conv_state.render_notes(), "\n".join(history_entries[-6:])]))
            app_hint = self._app_profiles.fenced_hint_for(target_app)
            if target_app:
                app_hint = f"active_target_app: {target_app}\n{app_hint}".strip()
            report = await planner.run(
                text,
                elements=latest_elements,
                frame_jpeg=latest_frame,
                frame_size=frame_size,
                history_notes=combined_history,
                app_notes=app_hint,
                observe_fn=lambda: (latest_frame, latest_elements, frame_size),
            )
            history_entries.append(f"task '{text[:80]}': {report.status} ({report.summary[:80]})")
            await send_op(
                "job.status",
                {
                    "status": report.status,
                    "summary": report.summary,
                    "turns": report.turns,
                    "executed": report.executed,
                    "blocked": report.blocked,
                    "denied": report.denied,
                },
            )

        try:
            while True:
                try:
                    msg = await (asyncio.wait_for(peer.recv(), timeout=5.0) if not authenticated else peer.recv())
                except asyncio.TimeoutError:
                    await send_op("protocol.error", {"code": "auth_timeout", "message": "handshake timed out"})
                    break
                if msg is None:
                    break
                kind, data = msg
                if kind == "bytes":
                    if not authenticated:
                        await send_op("protocol.error", {"code": "unauthenticated", "message": "handshake required"})
                        break
                    try:
                        frame = decode_media_frame(data)  # type: ignore[arg-type]
                    except ProtocolError as exc:
                        await send_op("protocol.error", {"code": "bad_frame", "message": str(exc)})
                        continue
                    if frame.kind == MediaKind.FRAME_JPEG:
                        latest_frame = frame.payload
                    continue

                try:
                    env = parse_envelope(data)  # type: ignore[arg-type]
                except ProtocolError as exc:
                    await send_op("protocol.error", {"code": "bad_envelope", "message": str(exc)})
                    continue

                if not authenticated:
                    if env.op != "session.open":
                        await send_op("protocol.error", {"code": "unauthenticated", "message": "expected session.open"})
                        break
                    nonce = str(env.payload["client_nonce"])
                    proof = str(env.payload["client_proof"])
                    if nonce in self._seen_nonces:
                        self._log_audit("auth", "replayed client nonce", "denied")
                        await send_op("protocol.error", {"code": "replay_detected", "message": "nonce already used"})
                        break
                    if not verify_client_proof(self._owner_token, nonce, proof):
                        self._log_audit("auth", "invalid client proof", "denied")
                        await send_op("protocol.error", {"code": "auth_failed", "message": "invalid client proof"})
                        break
                    self._seen_nonces.add(nonce)
                    req_mode = ExecutionMode(env.payload["mode"])
                    req_scope = CaptureScope(env.payload["scope"])
                    req_app = env.payload.get("target_app")
                    try:
                        effective_confirmations = self._org_policy.validate_session(
                            mode=req_mode,
                            planner_spec=self._provider.name,
                            target_app=req_app,
                            user_confirmations_requested=self._settings.require_confirmations,
                        )
                        hosted = self._hosted_services()
                    except (PermissionError, EgressDeniedError) as exc:
                        self._log_audit("org_policy", str(exc), "denied")
                        await send_op("protocol.error", {"code": "policy_denied", "message": str(exc)})
                        break

                    authenticated = True
                    sid = env.sid
                    platform = Platform(env.payload["platform"])
                    mode = req_mode
                    scope = req_scope
                    target_app = req_app
                    self._log_audit("session.open", f"platform={platform.value} mode={mode.value}", "ok")
                    import os

                    no_vision = os.environ.get("DESKPILOT_NO_VISION", "").strip() == "1"
                    await send_op(
                        "session.ready",
                        {
                            "mode": mode.value,
                            "scope": scope.value,
                            "engine_proof": engine_proof(self._owner_token, nonce),
                            "egress_services": hosted,
                            "workflows_enabled": True,
                            # H16: Signal local vision models to send frames, unless --no-vision is active.
                            "needs_vision": (not self._provider.name.startswith("demo:")) and (not no_vision),
                        },
                    )
                    continue

                if env.op == "session.mode":
                    if active_task and not active_task.done():
                        await send_op("protocol.error", {"code": "busy", "message": "cannot switch mode while busy"})
                        continue
                    next_mode = ExecutionMode(env.payload["mode"])
                    try:
                        effective_confirmations = self._org_policy.validate_session(
                            mode=next_mode,
                            planner_spec=self._provider.name,
                            target_app=target_app,
                            user_confirmations_requested=self._settings.require_confirmations,
                        )
                    except (PermissionError, EgressDeniedError) as exc:
                        await send_op("protocol.error", {"code": "policy_denied", "message": str(exc)})
                        continue
                    mode = next_mode
                    self._log_audit("session.mode", f"switched to {mode.value}", "ok")
                    await send_op("job.status", {"status": "mode_changed", "summary": mode.value})
                elif env.op == "runtime.consent":
                    services = env.payload.get("accepted_services", [])
                    if isinstance(services, list) and self._consent_ledger is not None:
                        self._consent_ledger.accept([str(s) for s in services])
                        self._log_audit("egress.consent", f"accepted={services}", "ok")
                elif env.op == "runtime.elements":
                    frame_size = (int(env.payload["frame_width"]), int(env.payload["frame_height"]))
                    latest_elements = list(env.payload.get("elements", []))
                elif env.op == "action.ack":
                    aid = str(env.payload.get("action_id", ""))
                    if aid in pending_acks and not pending_acks[aid].done():
                        pending_acks[aid].set_result(env.payload)
                elif env.op == "action.reject":
                    aid = str(env.payload.get("action_id", ""))
                    if aid in pending_acks and not pending_acks[aid].done():
                        pending_acks[aid].set_result({"ok": False, "detail": env.payload.get("reason", "rejected")})
                elif env.op == "approval.answer":
                    appr_id = str(env.payload.get("approval_id", ""))
                    if appr_id in pending_approvals and not pending_approvals[appr_id].done():
                        pending_approvals[appr_id].set_result(bool(env.payload.get("approved", False)))
                elif env.op == "emergency.stop":
                    stop_event.set()
                    if active_task and not active_task.done():
                        active_task.cancel()
                    for fut in pending_approvals.values():
                        if not fut.done():
                            fut.set_result(False)
                    for fut in pending_acks.values():
                        if not fut.done():
                            fut.set_result({"ok": False, "detail": "emergency_stop"})
                    self._log_audit("emergency.stop", env.payload["reason"], "stopped")
                    await send_op("job.status", {"status": "stopped", "summary": env.payload["reason"]})
                elif env.op == "user.prompt":
                    if active_task and not active_task.done():
                        await send_op("job.status", {"status": "busy", "summary": "another task is running"})
                        continue
                    raw_xy = env.payload.get("pointer_xy")
                    pxy: tuple[int, int] | None = None
                    if isinstance(raw_xy, list) and len(raw_xy) == 2:
                        pxy = (int(raw_xy[0]), int(raw_xy[1]))
                    active_task = asyncio.create_task(
                        run_prompt(
                            str(env.payload["text"]),
                            workflow_only=bool(env.payload.get("workflow_only", False)),
                            pointer_xy=pxy,
                        )
                    )
        finally:
            stop_event.set()
            if active_task and not active_task.done():
                active_task.cancel()
                try:
                    await active_task
                except (asyncio.CancelledError, Exception):
                    pass
