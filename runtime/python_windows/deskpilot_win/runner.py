"""Live Windows Runtime CLI client connecting to DeskPilot Engine over loopback WS."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "engine" / "src"))

from deskpilot_engine.capture import FrameChangeGate
from deskpilot_engine.session.consent import ConsentLedger
from deskpilot_engine.transport import (
    Envelope,
    MediaFlags,
    MediaKind,
    client_proof,
    connect_ws_client,
    encode_media_frame,
    generate_nonce,
    verify_engine_proof,
)

from .capture import capture_primary_display, mask_outside_rects, primary_display_size
from .input_executor import WindowsExecutor
from .killswitch import EscapeStopTracker, poll_windows_escape_pressed
from .process_identity import bind_target_app, list_visible_windows, verify_process_alive
from .uia_reader import inspect_window_controls_with_masks
from .win32_types import enable_per_monitor_dpi_awareness, is_windows


def run_doctor() -> int:
    """Read-only Windows environment check (moves nothing, captures nothing)."""
    enable_per_monitor_dpi_awareness()
    print(f"platform={sys.platform} is_windows={is_windows()}")
    w, h = primary_display_size()
    print(f"primary_display={w}x{h}")
    if is_windows():
        wins = list_visible_windows()
        print(f"visible_windows={len(wins)}")
        for win in wins[:5]:
            print(f"  - hwnd={win.hwnd} exe={win.exe_name} bounds={win.bounds}")
    print("doctor=ok")
    return 0


async def run_session(
    *,
    host: str,
    port: int,
    token: str,
    mode: str,
    scope: str,
    target_app: str | None,
    prompt: str | None,
    auto_deny: bool = True,
    accept_consent: bool = False,
    frame_interval_s: float = 0.5,
) -> int:
    enable_per_monitor_dpi_awareness()
    bound_proc = None
    bound_wins = []
    target_hwnd = None
    if scope == "app_only":
        if not target_app:
            print("app_only scope requires --target-app", file=sys.stderr)
            return 2
        bound_proc, bound_wins = bind_target_app(target_app)
        target_hwnd = bound_wins[0].hwnd
        print(f"bound app={bound_proc.exe_name} pid={bound_proc.pid} hwnd={target_hwnd}")

    executor = WindowsExecutor(mode=mode, target_hwnd=target_hwnd)
    esc_tracker = EscapeStopTracker()
    gate = FrameChangeGate()
    consent = ConsentLedger()
    stop_flag = asyncio.Event()
    peer = await connect_ws_client(host, port)
    sid = f"win-{int(time.time())}"
    seq = 0

    async def send_op(op: str, payload: dict) -> None:
        nonlocal seq
        seq += 1
        await peer.send_text(Envelope(op=op, seq=seq, sid=sid, ts_ms=time.time() * 1000.0, payload=payload).to_json())

    async def _esc_monitor() -> None:
        while not stop_flag.is_set():
            if esc_tracker.feed_edge(poll_windows_escape_pressed()):
                released = executor.release_all()
                await send_op("emergency.stop", {"reason": "double_escape", "released_inputs": released})
                stop_flag.set()
                print("emergency_stop=double_escape")
                return
            await asyncio.sleep(0.03)

    async def _frame_streamer() -> None:
        if not is_windows():
            return
        while not stop_flag.is_set():
            if bound_proc is not None and not verify_process_alive(bound_proc):
                released = executor.release_all()
                await send_op("emergency.stop", {"reason": "hook_lost", "released_inputs": released})
                stop_flag.set()
                print("scope_fail_closed=bound_process_exited")
                return
            try:
                img = capture_primary_display()
                flags = MediaFlags.NONE
                if scope == "app_only" and bound_wins:
                    img = mask_outside_rects(img, [w.bounds for w in bound_wins])
                    flags |= MediaFlags.APP_ONLY_MASKED
                keep, changed, _ = gate.should_keep(img.to_grayscale_thumb(), time.monotonic())
                if keep:
                    if not changed:
                        flags |= MediaFlags.HEARTBEAT
                    blob = encode_media_frame(MediaKind.FRAME_JPEG, img.encode_jpeg(), int(time.monotonic() * 1e6), flags)
                    await peer.send_bytes(blob)
            except Exception as exc:
                print(f"capture_warning={exc}", file=sys.stderr)
            await asyncio.sleep(frame_interval_s)

    bg_tasks: list[asyncio.Task[None]] = []
    try:
        nonce = generate_nonce()
        await send_op(
            "session.open",
            {
                "platform": "windows",
                "mode": mode,
                "scope": scope,
                "target_app": target_app,
                "target_pid": bound_proc.pid if bound_proc else None,
                "capabilities": ["accessibility", "app_launch"],
                "client_nonce": nonce,
                "client_proof": client_proof(token, nonce),
            },
        )
        raw_ready = await asyncio.wait_for(peer.recv(), timeout=5.0)
        if raw_ready is None:
            raise RuntimeError("engine closed connection during handshake")
        ready = json.loads(str(raw_ready[1]))
        if ready.get("op") != "session.ready" or not verify_engine_proof(token, nonce, ready["payload"]["engine_proof"]):
            raise RuntimeError("engine ownership proof failed; aborting before first frame")

        hosted = list(ready["payload"].get("egress_services", []))
        print(f"verified engine | mode={mode} scope={scope} hosted_services={hosted}")

        # Explicit egress consent before sending first frame to any cloud service.
        if hosted and not consent.is_cleared(hosted):
            if accept_consent:
                consent.accept(hosted)
            else:
                print(f"consent required for hosted services: {hosted} (pass --yes to accept)")
                return 2
            await send_op("runtime.consent", {"accepted_services": hosted})

        # Send initial sanitized accessibility snapshot (password controls excluded).
        if target_hwnd is not None:
            els, _secure_regions = inspect_window_controls_with_masks(target_hwnd)
            executor.update_elements(els)
            await send_op(
                "runtime.elements",
                {
                    "snapshot_id": "snap-1",
                    "frame_width": primary_display_size()[0],
                    "frame_height": primary_display_size()[1],
                    "elements": els,
                },
            )

        if not prompt:
            print("connection_check=ok (no prompt sent)")
            return 0

        # Start concurrent Esc killswitch & continuous change-gated frame streaming.
        bg_tasks.append(asyncio.create_task(_esc_monitor()))
        bg_tasks.append(asyncio.create_task(_frame_streamer()))

        await send_op("user.prompt", {"text": prompt, "source": "typed"})
        while not stop_flag.is_set():
            msg = await asyncio.wait_for(peer.recv(), timeout=15.0)
            if msg is None:
                break
            env = json.loads(str(msg[1]))
            op = env.get("op")
            if op == "action.dispatch":
                p = env["payload"]
                ack = executor.execute(p["verb"], p["args"], simulate=bool(p["simulate"]))
                await send_op("action.ack", {"action_id": p["action_id"], **ack})
            elif op == "approval.ask":
                p = env["payload"]
                approved = False
                if not auto_deny:
                    ans = input(f"APPROVE '{p['summary']}' ({p['reason']})? [y/N]: ").strip().lower()
                    approved = ans == "y"
                await send_op("approval.answer", {"approval_id": p["approval_id"], "approved": approved})
            elif op == "job.status":
                print(f"job_status={env['payload']}")
                return 0 if env["payload"].get("status") == "completed" else 1
    finally:
        stop_flag.set()
        for t in bg_tasks:
            t.cancel()
        if bg_tasks:
            await asyncio.gather(*bg_tasks, return_exceptions=True)
        executor.release_all()
        await peer.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="deskpilot-win", description="DeskPilot Windows Runtime MVP")
    parser.add_argument("--doctor", action="store_true", help="Run read-only Windows diagnostics")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9420)
    parser.add_argument("--mode", choices=["simulate", "silent", "control", "coach"], default="simulate")
    parser.add_argument("--scope", choices=["display", "app_only"], default="display")
    parser.add_argument("--target-app", default=None)
    parser.add_argument("--text", default=None)
    parser.add_argument("--yes", action="store_true", help="Accept listed hosted egress services")
    parser.add_argument("--interactive-approve", action="store_true")
    args = parser.parse_args(argv)

    if args.doctor:
        return run_doctor()

    token = os.environ.get("DESKPILOT_OWNER_TOKEN", "")
    if not token:
        print("DESKPILOT_OWNER_TOKEN env var is required to connect", file=sys.stderr)
        return 2
    return asyncio.run(
        run_session(
            host=args.host,
            port=args.port,
            token=token,
            mode=args.mode,
            scope=args.scope,
            target_app=args.target_app,
            prompt=args.text,
            auto_deny=not args.interactive_approve,
            accept_consent=args.yes,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
