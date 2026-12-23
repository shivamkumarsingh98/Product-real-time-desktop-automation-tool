"""CLI entry point for DeskPilot Engine (serve, route, egress-check, version)."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from pathlib import Path

from . import __version__
from .config import EngineSettings, ExecutionMode, Platform
from .dsl import parse_action_line
from .policy import EgressDeniedError, OrgPolicy, enforce_egress_policy, evaluate_action
from .providers import FailoverProvider, HttpStreamingProvider, ModelProvider, ScriptedDemoProvider
from .router import route_instant
from .session import SessionCoordinator
from .session.consent import ConsentLedger
from .telemetry import AuditLogger
from .transport import generate_owner_token, start_ws_server


def _build_single_provider(spec: str) -> ModelProvider:
    if spec.strip().lower().startswith("demo:"):
        return ScriptedDemoProvider(name=spec.strip())
    return HttpStreamingProvider(spec=spec.strip())


def _build_provider(spec: str) -> ModelProvider:
    parts = [p.strip() for p in spec.split(",") if p.strip()]
    if len(parts) <= 1:
        return _build_single_provider(parts[0] if parts else spec)
    return FailoverProvider([_build_single_provider(p) for p in parts])


async def _serve(host: str, port: int, provider_spec: str, local_only: bool) -> int:
    specs = [p.strip() for p in provider_spec.split(",") if p.strip()]
    hosted_all: list[str] = []
    isolation_notes: list[str] = []
    for sp in specs:
        dec = enforce_egress_policy(planner_spec=sp, local_only=local_only)
        hosted_all.extend(h for h in dec.hosted_services if h not in hosted_all)
        isolation_notes.extend(dec.isolation_notes)
    for note in isolation_notes:
        print(f"egress-note: {note}", file=sys.stderr, flush=True)
    generated = False
    token = os.environ.get("DESKPILOT_OWNER_TOKEN")
    if not token:
        token = generate_owner_token()
        generated = True
    data_dir = Path.home() / ".deskpilot"
    consent_path = data_dir / "consent.json"
    audit_path = data_dir / "audit.jsonl"
    settings = EngineSettings(host=host, port=port, local_only=local_only)
    coordinator = SessionCoordinator(
        owner_token=token,
        settings=settings,
        provider=_build_provider(provider_spec),
        org_policy=OrgPolicy(force_local_only=local_only),
        consent_ledger=ConsentLedger.load(consent_path),
        audit_logger=AuditLogger(audit_path),
    )
    server, bound_port = await start_ws_server(host, port, coordinator.handle_peer)
    if generated:
        print(f"generated DESKPILOT_OWNER_TOKEN={token}", file=sys.stderr, flush=True)
    print(
        f"deskpilot-engine listening on ws://{host}:{bound_port}/ws/session "
        f"(provider={provider_spec}, hosted={hosted_all})",
        flush=True,
    )
    async with server:
        await server.serve_forever()
    return 0


async def _ping_llm(provider_spec: str) -> int:
    from .providers import PlannerRequest

    provider = _build_provider(provider_spec)
    req = PlannerRequest(
        goal='Reply with only: complete "pong"',
        platform="windows",
        mode="simulate",
        frame_jpeg=None,
        elements=[],
        max_tokens=40,
    )
    chunks: list[str] = []
    async for chunk in provider.stream_turn(req):
        chunks.append(chunk.text)
    reply = "".join(chunks).strip()
    print(f"PING OK ({provider_spec}): {reply!r}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="deskpilot-engine", description="DeskPilot Orchestration Engine")
    parser.add_argument("--version", action="store_true", help="Print engine version and exit")
    parser.add_argument("--serve", action="store_true", help="Run loopback WebSocket session server")
    parser.add_argument("--ping-llm", action="store_true", help="Send a tiny text test to --provider and exit")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=9420, help="Bind port (default: 9420)")
    parser.add_argument("--provider", default="demo:scripted", help="Planner spec (vendor:model)")
    parser.add_argument("--no-vision", action="store_true", help="Send text-only prompts (for non-vision models)")
    parser.add_argument("--local-only", action="store_true", help="Block all hosted cloud egress")
    parser.add_argument("--route", type=str, help="Dry-run instant router + safety evaluation on a phrase")
    parser.add_argument("--platform", choices=[p.value for p in Platform], default=Platform.WINDOWS.value)
    parser.add_argument("--mode", choices=[m.value for m in ExecutionMode], default=ExecutionMode.SIMULATE.value)
    args = parser.parse_args(argv)

    if args.version:
        print(f"deskpilot-engine {__version__}")
        return 0

    if args.no_vision:
        os.environ["DESKPILOT_NO_VISION"] = "1"

    if args.ping_llm:
        try:
            return asyncio.run(_ping_llm(args.provider))
        except Exception as exc:
            print(f"PING FAILED ({args.provider}): {exc}", file=sys.stderr)
            return 1

    if args.serve:
        try:
            return asyncio.run(_serve(args.host, args.port, args.provider, args.local_only))
        except EgressDeniedError as exc:
            print(f"egress denied: {exc}", file=sys.stderr)
            return 2
        except KeyboardInterrupt:
            return 0

    if args.route:
        platform = Platform(args.platform)
        mode = ExecutionMode(args.mode)
        node = route_instant(args.route, platform=platform)
        if node is None:
            print("ROUTE: fallback_to_planner")
            return 0
        parsed = parse_action_line(node.raw, mode=mode)
        if parsed is None:
            print("PARSE: empty")
            return 1
        result = evaluate_action(node, mode=mode, platform=platform)
        print(f"ROUTE: {node.raw} | POLICY: {result.decision.value} ({result.layer}: {result.reason})")
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
