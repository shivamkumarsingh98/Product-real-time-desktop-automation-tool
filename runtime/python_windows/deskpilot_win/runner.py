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

from .capture import capture_virtual_desktop, mask_outside_rects, primary_display_size
from .displays import virtual_desktop_bounds
from .input_executor import WindowsExecutor
from .killswitch import EscapeStopTracker, poll_windows_escape_pressed
from .process_identity import bind_target_app, list_visible_windows, verify_process_alive
from .uia_bridge import UiaBridge, UiaBridgeError
from .uia_native import snapshot_native_uia
from .uia_reader import inspect_window_controls_with_masks
from .win32_types import enable_per_monitor_dpi_awareness, get_cursor_position, is_windows
from .window_tracker import ActiveWindowTracker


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
    auto_approve_close: bool = False,
    accept_consent: bool = False,
    frame_interval_s: float = 0.5,
    on_agent_reply: object | None = None,
    on_confirm_ask: object | None = None,
    shared_uia_bridge: UiaBridge | None = None,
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

    import threading

    thread_stop = threading.Event()
    owns_uia_bridge = shared_uia_bridge is None
    uia_bridge: UiaBridge | None = shared_uia_bridge if shared_uia_bridge is not None else (UiaBridge() if is_windows() else None)
    executor = WindowsExecutor(mode=mode, target_hwnd=target_hwnd, stop_event=thread_stop, uia_bridge=uia_bridge)
    esc_tracker = EscapeStopTracker()
    gate = FrameChangeGate()
    consent = ConsentLedger()
    stop_flag = asyncio.Event()
    snap_seq = 0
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
                thread_stop.set()
                stop_flag.set()
                released = executor.release_all()
                await send_op("emergency.stop", {"reason": "double_escape", "released_inputs": released})
                print("emergency_stop=double_escape")
                return
            await asyncio.sleep(0.03)

    warned_capture = False

    win_tracker = ActiveWindowTracker(ignore_consoles=True)

    async def _send_element_snapshot() -> int:
        nonlocal snap_seq
        if not is_windows():
            return 0
        t_snap = time.monotonic()
        vd = virtual_desktop_bounds()
        hwnd = int(target_hwnd or 0)
        if hwnd == 0:
            tracked = win_tracker.refresh()
            if tracked is not None:
                hwnd = tracked.hwnd
        els: list[dict] = []
        sec_regions: list[tuple[int, int, int, int]] = []
        # Fast path: zero-PowerShell in-process UIA if `uiautomation` is installed.
        native_snap = await asyncio.to_thread(snapshot_native_uia, hwnd, origin=(vd.x, vd.y))
        if native_snap is not None and native_snap.elements:
            els = native_snap.elements
            sec_regions = native_snap.secure_regions
        elif uia_bridge is not None:
            try:
                snap = await asyncio.to_thread(uia_bridge.snapshot, hwnd, origin=(vd.x, vd.y))
                els = snap.elements
                sec_regions = snap.secure_regions
            except UiaBridgeError as exc:
                print(f"uia_fallback={exc.code}", file=sys.stderr)
        if not els and target_hwnd is not None:
            els, sec_regions = inspect_window_controls_with_masks(target_hwnd, origin=(vd.x, vd.y))
        executor.update_elements(els)
        executor.secure_regions = sec_regions
        snap_seq += 1
        snap_ms = round((time.monotonic() - t_snap) * 1000.0)
        preview_names = [str(e.get("name", "")) for e in els if e.get("name")][:6]
        print(f"ui_snapshot=#{snap_seq} elements={len(els)} uia_ms={snap_ms} target={win_tracker.format_summary()} sample={preview_names}")
        await send_op(
            "runtime.elements",
            {
                "snapshot_id": f"snap-{snap_seq}",
                "frame_width": vd.width,
                "frame_height": vd.height,
                "elements": els,
            },
        )
        return len(els)

    async def _wait_for_window_ready(max_wait_s: float = 2.0, poll_s: float = 0.3) -> None:
        """Poll UIA instead of sleeping blindly after launch; return once elements appear and stabilize."""
        deadline = time.monotonic() + max_wait_s
        last_count = -1
        while time.monotonic() < deadline and not stop_flag.is_set():
            await asyncio.sleep(poll_s)
            count = await _send_element_snapshot()
            if count > 0 and count == last_count:
                return
            last_count = count

    async def _send_one_frame() -> bool:
        nonlocal warned_capture
        if not is_windows():
            return False
        if bound_proc is not None and not verify_process_alive(bound_proc):
            released = executor.release_all()
            await send_op("emergency.stop", {"reason": "hook_lost", "released_inputs": released})
            stop_flag.set()
            print("scope_fail_closed=bound_process_exited")
            return False
        try:
            # H8: Capture full virtual desktop across all connected displays.
            img, (ox, oy) = capture_virtual_desktop()
            flags = MediaFlags.NONE
            if scope == "app_only" and bound_wins:
                rel_rects = [(w.bounds[0] - ox, w.bounds[1] - oy, w.bounds[2], w.bounds[3]) for w in bound_wins]
                img = mask_outside_rects(img, rel_rects)
                flags |= MediaFlags.APP_ONLY_MASKED
            keep, changed, _ = gate.should_keep(img.to_grayscale_thumb(), time.monotonic())
            if keep:
                if not changed:
                    flags |= MediaFlags.HEARTBEAT
                blob = encode_media_frame(MediaKind.FRAME_JPEG, img.encode_jpeg(), int(time.monotonic() * 1e6), flags)
                await peer.send_bytes(blob)
            return True
        except Exception as exc:
            if not warned_capture:
                print(f"capture_warning={exc}", file=sys.stderr)
                warned_capture = True
            return not isinstance(exc, ModuleNotFoundError)

    async def _frame_streamer() -> None:
        while not stop_flag.is_set():
            ok = await _send_one_frame()
            if not ok:
                return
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
        needs_vision = bool(ready["payload"].get("needs_vision", bool(hosted)))
        print(f"verified engine | mode={mode} scope={scope} hosted_services={hosted} needs_vision={needs_vision}")

        # Explicit egress consent before sending first frame to any cloud service.
        if hosted and not consent.is_cleared(hosted):
            if accept_consent:
                consent.accept(hosted)
            else:
                print(f"consent required for hosted services: {hosted} (pass --yes to accept)")
                return 2
            await send_op("runtime.consent", {"accepted_services": hosted})

        # Send initial sanitized UIA accessibility snapshot (password controls excluded).
        await _send_element_snapshot()

        if not prompt:
            print("connection_check=ok (no prompt sent)")
            return 0

        # Start concurrent Esc killswitch; capture frames for hosted OR local vision models (H16).
        bg_tasks.append(asyncio.create_task(_esc_monitor()))
        if needs_vision:
            if await _send_one_frame():
                bg_tasks.append(asyncio.create_task(_frame_streamer()))

        # H6: Attach real live cursor position so instant "click"/"scroll" act at pointer.
        cx, cy = get_cursor_position()
        await send_op("user.prompt", {"text": prompt, "source": "typed", "pointer_xy": [cx, cy]})
        while not stop_flag.is_set():
            try:
                msg = await asyncio.wait_for(peer.recv(), timeout=60.0)
            except asyncio.TimeoutError:
                print("engine_timeout=no response within 60s", file=sys.stderr)
                return 1
            if msg is None or stop_flag.is_set():
                break
            env = json.loads(str(msg[1]))
            op = env.get("op")
            if op == "overlay.status":
                msg_text = str(env.get("payload", {}).get("text", "")).strip()
                if msg_text:
                    print(f"agent_says={msg_text}")
                    if callable(on_agent_reply):
                        on_agent_reply(msg_text)
            elif op == "action.dispatch":
                if stop_flag.is_set():
                    break
                p = env["payload"]
                ack = await asyncio.to_thread(executor.execute, p["verb"], p["args"], simulate=bool(p["simulate"]))
                print(
                    f"action_exec={p['verb']} args={p['args']} ok={ack.get('ok')} detail={ack.get('detail', '')}"
                )
                await send_op("action.ack", {"action_id": p["action_id"], **ack})
                # Poll until newly launched apps render UIA controls instead of fixed blind sleeps.
                if ack.get("ok") and p["verb"] == "launch":
                    await _wait_for_window_ready()
                elif ack.get("ok") and p["verb"] == "close_app":
                    await asyncio.sleep(0.5)
                    await _send_element_snapshot()
                elif ack.get("ok") and p["verb"] in {"tap", "fill", "select", "pointer_tap", "chord"}:
                    await _send_element_snapshot()
            elif op == "approval.ask":
                p = env["payload"]
                summary_str = str(p.get("summary", ""))
                reason_str = str(p.get("reason", ""))
                approved = False
                if auto_approve_close and summary_str.startswith("close_app "):
                    approved = True
                    print(f"auto_approved={summary_str} (graceful WM_CLOSE)")
                elif callable(on_confirm_ask):
                    approved = bool(await asyncio.to_thread(on_confirm_ask, summary_str, reason_str))
                elif not auto_deny:
                    if sys.stdin is not None and sys.stdin.isatty():
                        try:
                            ans = input(f"APPROVE '{summary_str}' ({reason_str})? [y/N]: ").strip().lower()
                            approved = ans == "y"
                        except (EOFError, OSError):
                            approved = False
                    elif is_windows():
                        # Headless / floating pill mode: show native Windows Yes/No dialog instead of crashing on EOF.
                        import ctypes

                        MB_YESNO = 0x00000004
                        MB_ICONQUESTION = 0x00000020
                        MB_TOPMOST = 0x00040000
                        IDYES = 6
                        res = ctypes.windll.user32.MessageBoxW(  # type: ignore[attr-defined]
                            0,
                            f"Allow this action?\n\n{summary_str}\n\nReason: {reason_str}",
                            "DeskPilot Confirmation",
                            MB_YESNO | MB_ICONQUESTION | MB_TOPMOST,
                        )
                        approved = int(res) == IDYES
                await send_op("approval.answer", {"approval_id": p["approval_id"], "approved": approved})
            elif op == "job.status":
                payload = env["payload"]
                print(f"job_status={payload}")
                status = str(payload.get("status", ""))
                summary = str(payload.get("summary", ""))
                if status == "needs_input":
                    return 0
                if status != "completed":
                    return 1
                # Return distinct exit code 3 when demo planner only previewed without executing anything.
                if summary.startswith("Previewed goal:") and int(payload.get("executed", 0)) == 0:
                    return 3
                return 0
    finally:
        stop_flag.set()
        thread_stop.set()
        for t in bg_tasks:
            t.cancel()
        if bg_tasks:
            await asyncio.gather(*bg_tasks, return_exceptions=True)
        executor.release_all()
        if owns_uia_bridge and uia_bridge is not None:
            uia_bridge.close()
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
    parser.add_argument("--approve-close", action="store_true", help="Auto-approve graceful close_app (WM_CLOSE)")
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
            auto_approve_close=args.approve_close,
            accept_consent=args.yes,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
