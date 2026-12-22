"""Clean-room MCP tool gateway exposing DeskPilot through strict safety & egress checks."""

from __future__ import annotations

import hmac
import json
from dataclasses import dataclass, field
from typing import Any

from ..config import ExecutionMode, Platform
from ..dsl import ParseRejection, parse_action_line
from ..policy import Decision, EgressDeniedError, OrgPolicy, enforce_egress_policy, evaluate_action

MCP_TOOLS: list[dict[str, Any]] = [
    {"name": "deskpilot_observe", "description": "Return current sanitized state, mode, and active task status."},
    {"name": "deskpilot_act", "description": "Validate and gate one DSL action line through the safety policy."},
    {"name": "deskpilot_set_mode", "description": "Switch mode (simulate|silent|control|coach) while idle."},
    {"name": "deskpilot_run_task", "description": "Validate provider egress and queue a desktop task."},
    {"name": "deskpilot_stop", "description": "Immediately cancel active work."},
]


def verify_bearer_token(expected_token: str, auth_header: str | None) -> bool:
    """Constant-time bearer token check for loopback HTTP MCP transport."""
    if not expected_token or not auth_header or not auth_header.startswith("Bearer "):
        return False
    candidate = auth_header[7:].strip()
    return hmac.compare_digest(expected_token, candidate)


@dataclass
class McpGateway:
    """JSON-RPC 2.0 tool handler enforcing the exact same policy engine as direct sessions."""

    platform: Platform = Platform.WINDOWS
    mode: ExecutionMode = ExecutionMode.SIMULATE
    busy: bool = False
    allowed_providers: tuple[str, ...] = ()
    local_only: bool = False
    org_policy: OrgPolicy | None = None
    trusted_elements: list[dict[str, Any]] = field(default_factory=list)
    queued_tasks: list[dict[str, Any]] = field(default_factory=list)
    stopped: bool = False

    def list_tools(self) -> list[dict[str, Any]]:
        return list(MCP_TOOLS)

    def handle_call(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if tool_name == "deskpilot_observe":
            return {
                "ok": True,
                "platform": self.platform.value,
                "mode": self.mode.value,
                "busy": self.busy,
                "queued_count": len(self.queued_tasks),
            }

        if tool_name == "deskpilot_stop":
            self.stopped = True
            self.busy = False
            self.queued_tasks.clear()
            return {"ok": True, "stopped": True}

        if tool_name == "deskpilot_set_mode":
            if self.busy:
                return {"ok": False, "error": "cannot switch mode while a task is running"}
            raw_mode = str(arguments.get("mode", ""))
            try:
                next_mode = ExecutionMode(raw_mode)
            except ValueError:
                return {"ok": False, "error": f"invalid mode: {raw_mode}"}
            if self.org_policy is not None:
                try:
                    self.org_policy.validate_session(mode=next_mode, planner_spec="demo:scripted")
                except (PermissionError, EgressDeniedError) as exc:
                    return {"ok": False, "error": str(exc)}
            self.mode = next_mode
            return {"ok": True, "mode": self.mode.value}

        if tool_name == "deskpilot_act":
            line = str(arguments.get("line", ""))
            parsed = parse_action_line(line, mode=self.mode)
            if parsed is None:
                return {"ok": False, "error": "no executable command found"}
            if isinstance(parsed, ParseRejection):
                return {"ok": False, "decision": Decision.BLOCK.value, "reason": parsed.reason}
            # SECURITY: Never trust caller-supplied element metadata; use runtime-observed table only.
            target_el = None
            if "element_id" in parsed.args:
                el_id = int(parsed.args["element_id"])
                target_el = next((e for e in self.trusted_elements if int(e.get("id", -1)) == el_id), None)
            verdict = evaluate_action(
                parsed,
                mode=self.mode,
                platform=self.platform,
                target_element=target_el,
                elements=self.trusted_elements,
            )
            return {
                "ok": verdict.decision == Decision.ALLOW,
                "decision": verdict.decision.value,
                "layer": verdict.layer,
                "reason": verdict.reason,
                "command": parsed.raw,
            }

        if tool_name == "deskpilot_run_task":
            text = str(arguments.get("text", "")).strip()
            provider = str(arguments.get("provider", "demo:scripted"))
            if not text:
                return {"ok": False, "error": "task text is required"}
            try:
                egress = enforce_egress_policy(
                    planner_spec=provider,
                    allowed_vendors_or_specs=self.allowed_providers,
                    local_only=self.local_only,
                )
            except EgressDeniedError as exc:
                return {"ok": False, "error": str(exc)}
            task_id = f"task-{len(self.queued_tasks) + 1}"
            self.queued_tasks.append({"id": task_id, "text": text, "provider": egress.planner_spec})
            self.stopped = False
            return {"ok": True, "task_id": task_id, "hosted_services": list(egress.hosted_services)}

        return {"ok": False, "error": f"unknown MCP tool: {tool_name}"}

    def handle_jsonrpc(self, request: dict[str, Any]) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 MCP message (initialize, tools/list, tools/call)."""
        req_id = request.get("id")
        method = str(request.get("method", ""))
        params = request.get("params") if isinstance(request.get("params"), dict) else {}

        if method == "notifications/initialized":
            return None
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "serverInfo": {"name": "deskpilot-mcp", "version": "0.1.0"},
                    "capabilities": {"tools": {}},
                },
            }
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self.list_tools()}}
        if method == "tools/call":
            name = str(params.get("name", ""))
            args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            res = self.handle_call(name, args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": json.dumps(res)}], "isError": not res.get("ok", False)},
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(self) -> int:
        """Run blocking JSON-RPC 2.0 MCP loop over stdin/stdout."""
        import sys

        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError:
                err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
                sys.stdout.write(json.dumps(err) + "\n")
                sys.stdout.flush()
                continue
            resp = self.handle_jsonrpc(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
        return 0
