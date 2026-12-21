"""CLI entry point for DeskPilot Engine (serve, route, egress-check, version)."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from . import __version__
from .config import EngineSettings, ExecutionMode, Platform
from .dsl import parse_action_line
from .policy import EgressDeniedError, enforce_egress_policy, evaluate_action
from .providers import HttpStreamingProvider, ModelProvider, ScriptedDemoProvider
from .router import route_instant
from .session import SessionCoordinator
from .transport import generate_owner_token, start_ws_server


def _build_provider(spec: str) -> ModelProvider:
    if spec.strip().lower().startswith("demo:"):
        return ScriptedDemoProvider(name=spec.strip())
    return HttpStreamingProvider(spec=spec.strip())


async def _serve(host: str, port: int, provider_spec: str, local_only: bool) -> int:
    decision = enforce_egress_policy(planner_spec=provider_spec, local_only=local_only)
    for note in decision.isolation_notes:
        print(f"egress-note: {note}", file=sys.stderr, flush=True)
    token = os.environ.get("DESKPILOT_OWNER_TOKEN") or generate_owner_token()
    settings = EngineSettings(host=host, port=port, local_only=local_only)
    coordinator = SessionCoordinator(owner_token=token, settings=settings, provider=_build_provider(provider_spec))
    server, bound_port = await start_ws_server(host, port, coordinator.handle_peer)
    print(
        f"deskpilot-engine listening on ws://{host}:{bound_port}/ws/session "
        f"(provider={provider_spec}, hosted={list(decision.hosted_services)})",
        flush=True,
    )
    async with server:
        await server.serve_forever()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="deskpilot-engine", description="DeskPilot Orchestration Engine")
    parser.add_argument("--version", action="store_true", help="Print engine version and exit")
    parser.add_argument("--serve", action="store_true", help="Run loopback WebSocket session server")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=9420, help="Bind port (default: 9420)")
    parser.add_argument("--provider", default="demo:scripted", help="Planner spec (vendor:model)")
    parser.add_argument("--local-only", action="store_true", help="Block all hosted cloud egress")
    parser.add_argument("--route", type=str, help="Dry-run instant router + safety evaluation on a phrase")
    parser.add_argument("--platform", choices=[p.value for p in Platform], default=Platform.WINDOWS.value)
    parser.add_argument("--mode", choices=[m.value for m in ExecutionMode], default=ExecutionMode.SIMULATE.value)
    args = parser.parse_args(argv)

    if args.version:
        print(f"deskpilot-engine {__version__}")
        return 0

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
