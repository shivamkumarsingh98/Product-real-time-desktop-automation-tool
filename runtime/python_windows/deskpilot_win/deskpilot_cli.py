"""Unified single-command DeskPilot launcher (`deskpilot setup | run | doctor | report`)."""

from __future__ import annotations

import argparse
import atexit
import json
import os
import platform
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "engine" / "src"))

from .app_logging import EVENTS_FILE, LOG_FILE, get_app_logger
from .dashboard_ui import DashboardUI
from .floating_pill import launch_pill_app
from .mic_winmm import mic_device_count, record_pcm16
from .privacy_telemetry import (
    build_github_issue_url,
    build_redacted_last_failure_report,
    is_telemetry_enabled,
    set_telemetry_enabled,
)
from .runner import run_doctor
from .uia_native import is_native_uia_available
from .updater import CURRENT_VERSION, check_latest_release
from .vault import (
    CONFIG_FILE,
    get_or_create_owner_token,
    load_config,
    retrieve_api_key,
    save_config,
    store_api_key,
)
from .win32_types import is_windows

DEFAULT_PROVIDER = "openai-compatible:openai/gpt-oss-120b"
DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
LOCK_FILE = CONFIG_FILE.parent / "deskpilot.lock"


def pick_free_port(host: str = "127.0.0.1", preferred: int = 9420) -> int:
    """Return `preferred` when available, otherwise let the OS assign a free ephemeral port."""
    if preferred > 0:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind((host, preferred))
                return preferred
            except OSError:
                pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def kill_process_tree(pid: int) -> None:
    """Terminate a process AND all of its children (prevents orphan deskpilot_engine on Windows)."""
    if pid <= 0:
        return
    if is_windows():
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return
        except Exception:
            pass
    try:
        os.kill(pid, 15)
    except OSError:
        pass


class SingleInstanceLock:
    """Non-blocking OS file lock so only one DeskPilot runtime runs at a time."""

    def __init__(self, lock_path: Path | None = None) -> None:
        self.path = lock_path or LOCK_FILE
        self._fh: object | None = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = self.path.open("a+b")
        try:
            fh.seek(0)
            if fh.tell() == 0 and self.path.stat().st_size == 0:
                fh.write(b"1")
                fh.flush()
            fh.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._fh = fh
            return True
        except OSError:
            fh.close()
            return False

    def release(self) -> None:
        fh = self._fh
        if fh is None:
            return
        self._fh = None
        try:
            fh.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            fh.close()
        except OSError:
            pass

    def __enter__(self) -> "SingleInstanceLock":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


def cmd_doctor() -> int:
    print(f"deskpilot_version={CURRENT_VERSION}")
    print(f"os={platform.system()} {platform.version()}")
    print(f"python={sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")
    print(f"mic_devices={mic_device_count()}")
    print(f"native_uia={is_native_uia_available()}")
    print(f"config_file={CONFIG_FILE} exists={CONFIG_FILE.exists()}")
    print(f"telemetry_opt_in={is_telemetry_enabled()}")
    key_present = bool(retrieve_api_key("groq") or retrieve_api_key("gemini") or os.environ.get("DESKPILOT_API_KEY"))
    print(f"api_key_configured={key_present}")
    return run_doctor()


def compute_adaptive_vad_threshold(ambient_rms: float, speech_rms: float) -> float:
    """Compute a safe per-device VAD threshold between ambient noise floor and user speech."""
    if speech_rms <= ambient_rms:
        return 0.008
    raw = ambient_rms + (speech_rms - ambient_rms) * 0.30
    return round(max(0.004, min(0.025, raw)), 4)


def cmd_setup() -> int:
    print("=== DeskPilot Setup Wizard ===")
    print(f"OS: {platform.system()} {platform.version()}")
    mics = mic_device_count()
    print(f"Microphone devices found: {mics}")
    if is_windows() and mics == 0:
        print("WARNING: No microphone detected. Plug in or enable a mic in Windows Settings.")

    token = get_or_create_owner_token()
    print(f"Generated/verified unique random owner token ({len(token)} chars, stored locally).")

    cfg = load_config()
    provider_choice = input("Choose AI provider [1=Groq (default), 2=Gemini, 3=Offline Demo]: ").strip() or "1"
    if provider_choice == "2":
        cfg["provider"] = "gemini:gemini-2.5-flash"
        cfg["base_url"] = ""
        key_name = "gemini"
    elif provider_choice == "3":
        cfg["provider"] = "demo:scripted"
        cfg["base_url"] = ""
        key_name = ""
    else:
        cfg["provider"] = DEFAULT_PROVIDER
        cfg["base_url"] = DEFAULT_BASE_URL
        key_name = "groq"

    if key_name:
        api_key = input(f"Paste your {key_name.upper()} API key (leave blank to skip): ").strip()
        if api_key:
            ok, detail = store_api_key(key_name, api_key)
            if ok:
                print("API key saved securely in Windows Credential Manager.")
            else:
                print(f"Note: {detail}. You can install 'keyring' or set DESKPILOT_API_KEY env var.")

    stt_choice = input(
        "Voice-to-text engine [1=Groq Whisper Turbo (~0.3s, best accuracy, default), 2=Offline local Whisper]: "
    ).strip() or "1"
    if stt_choice == "2":
        cfg["stt_backend"] = "faster-whisper"
        model = input("Whisper model size [base (fast, default) / small (more accurate)]: ").strip().lower()
        cfg["whisper_model"] = "small" if model == "small" else "base"
    else:
        cfg["stt_backend"] = "groq-whisper"
        cfg["whisper_model"] = "base"

    opt_in = input("Share anonymous failure timings/error codes (NO transcripts/screenshots)? [y/N]: ").strip().lower()
    set_telemetry_enabled(opt_in == "y")
    save_config(cfg)

    if is_windows() and mics > 0:
        do_mic = input("Run mic calibration test now (2s quiet + 2s speech)? [Y/n]: ").strip().lower()
        if do_mic != "n":
            from deskpilot_engine.speech import pcm16_rms

            print("Stay quiet for 2 seconds (measuring room noise)...")
            amb_rms = pcm16_rms(record_pcm16(2.0))
            print("Now say 'open notepad' clearly for 2 seconds...")
            sp_rms = pcm16_rms(record_pcm16(2.0))
            vad_t = compute_adaptive_vad_threshold(amb_rms, sp_rms)
            cfg["vad_threshold"] = vad_t
            save_config(cfg)
            print(f"Calibrated mic threshold={vad_t} (ambient={amb_rms:.4f}, speech={sp_rms:.4f})")

    print("\nSetup complete! Run: deskpilot ui  (or: deskpilot run)")
    return 0


def wait_for_port(host: str, port: int, *, timeout_s: float = 5.0, poll_s: float = 0.05) -> bool:
    """Poll until a loopback TCP port accepts connections or timeout expires."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.25):
                return True
        except OSError:
            time.sleep(poll_s)
    return False


def cmd_report(*, send: bool = False) -> int:
    import webbrowser

    report = build_redacted_last_failure_report(EVENTS_FILE)
    if report is None:
        print(f"No failed voice event found locally ({EVENTS_FILE}).")
        return 0
    print("=== Redacted Last Failure Report (Preview) ===")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if send:
        url = build_github_issue_url(report)
        print(f"Opening prefilled GitHub Issue in browser (review before submitting):\n{url}")
        webbrowser.open(url)
    return 0


def cmd_run(*, port: int = 9420, mode: str = "control", approve_close: bool = True) -> int:
    logger = get_app_logger()
    runtime_kind = "frozen" if getattr(sys, "frozen", False) else "source"
    session_id = uuid.uuid4().hex[:8]
    lock = SingleInstanceLock()
    if not lock.acquire():
        msg = "DeskPilot pehle se chal raha hai (already running)."
        logger.warning("single_instance_blocked session_id=%s ver=%s runtime=%s", session_id, CURRENT_VERSION, runtime_kind)
        print(msg, file=sys.stderr, flush=True)
        return 1
    try:
        return _cmd_run_locked(
            logger=logger,
            runtime_kind=runtime_kind,
            session_id=session_id,
            port=port,
            mode=mode,
            approve_close=approve_close,
        )
    finally:
        lock.release()


def _cmd_run_locked(
    *,
    logger: object,
    runtime_kind: str,
    session_id: str,
    port: int,
    mode: str,
    approve_close: bool,
) -> int:
    cfg = load_config()
    token = get_or_create_owner_token()
    provider = str(cfg.get("provider") or DEFAULT_PROVIDER)
    base_url = str(cfg.get("base_url") or DEFAULT_BASE_URL)
    whisper_model = str(cfg.get("whisper_model") or "base")
    key_name = "gemini" if provider.startswith("gemini:") else "groq"
    api_key = retrieve_api_key(key_name)
    default_stt = "groq-whisper" if (key_name == "groq" and api_key) else "faster-whisper"
    stt_backend = str(cfg.get("stt_backend") or default_stt)
    vad_threshold = str(cfg.get("vad_threshold") or "0.005")
    chosen_port = pick_free_port("127.0.0.1", preferred=port)
    if chosen_port != port and port > 0:
        logger.warning("port_reassigned requested=%s assigned=%s session_id=%s", port, chosen_port, session_id)
        print(f"Port {port} busy — switched to free port {chosen_port}.", flush=True)
    logger.info(
        "session_start id=%s ver=%s runtime=%s provider=%s stt=%s port=%s mode=%s vad=%s",
        session_id,
        CURRENT_VERSION,
        runtime_kind,
        provider,
        stt_backend,
        chosen_port,
        mode,
        vad_threshold,
    )

    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["DESKPILOT_OWNER_TOKEN"] = token
    env["PYTHONPATH"] = f"{ROOT / 'runtime' / 'python_windows'};{ROOT / 'engine' / 'src'}"
    if base_url and provider.startswith("openai-compatible:"):
        env["DESKPILOT_OPENAI_COMPATIBLE_BASE_URL"] = base_url
    if api_key and not env.get("DESKPILOT_API_KEY"):
        env["DESKPILOT_API_KEY"] = api_key

    stt_lang = str(cfg.get("language") or "en")
    voice_argv = [
        "--backend",
        stt_backend,
        "--model",
        whisper_model,
        "--language",
        stt_lang,
        "--hands-free",
        "--stream-vad",
        "--seconds",
        "2.5",
        "--vad-threshold",
        vad_threshold,
        "--port",
        str(chosen_port),
        "--mode",
        mode,
        "--session-id",
        session_id,
        "--yes",
        "--speak",
    ]
    if approve_close:
        voice_argv.append("--approve-close")
    else:
        voice_argv.append("--interactive-approve")
    engine_argv = [
        "--serve",
        "--port",
        str(chosen_port),
        "--no-vision",
        "--provider",
        provider,
    ]
    print(f"Starting DeskPilot engine (provider={provider}, port={chosen_port})...", flush=True)

    # When frozen with PyInstaller, run engine inside a daemon thread so no external Python is required.
    if getattr(sys, "frozen", False):
        os.environ.update(
            {
                "DESKPILOT_OWNER_TOKEN": token,
                **(
                    {"DESKPILOT_OPENAI_COMPATIBLE_BASE_URL": base_url}
                    if base_url and provider.startswith("openai-compatible:")
                    else {}
                ),
                **({"DESKPILOT_API_KEY": api_key} if api_key and not os.environ.get("DESKPILOT_API_KEY") else {}),
            }
        )
        from deskpilot_engine.cli import main as engine_main
        from .voice_runner import main as voice_main

        def _engine_target() -> None:
            try:
                engine_main(engine_argv)
            except Exception as exc:
                logger.error("engine_crash id=%s err=%s", session_id, exc)
                print(f"engine_error={exc}", file=sys.stderr, flush=True)

        t = threading.Thread(target=_engine_target, daemon=True)
        t.start()
        if not wait_for_port("127.0.0.1", chosen_port, timeout_s=5.0):
            logger.error("engine_not_ready id=%s port=%s", session_id, chosen_port)
            print("Engine did not become ready in time.", file=sys.stderr, flush=True)
            return 1
        return int(voice_main(voice_argv))

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    engine_proc = subprocess.Popen(
        [sys.executable, "-m", "deskpilot_engine", *engine_argv],
        env=env,
        creationflags=creation_flags,
    )

    def _cleanup_engine() -> None:
        if engine_proc.poll() is None:
            kill_process_tree(engine_proc.pid)

    atexit.register(_cleanup_engine)
    try:
        if not wait_for_port("127.0.0.1", chosen_port, timeout_s=5.0) or engine_proc.poll() is not None:
            logger.error("engine_exit_startup id=%s rc=%s port=%s", session_id, engine_proc.returncode, chosen_port)
            print("Engine exited unexpectedly during startup.", file=sys.stderr, flush=True)
            return engine_proc.returncode or 1
        return subprocess.call([sys.executable, "-m", "deskpilot_win.voice_runner", *voice_argv], env=env)
    finally:
        _cleanup_engine()
        try:
            atexit.unregister(_cleanup_engine)
        except Exception:
            pass


def cmd_update() -> int:
    info = check_latest_release()
    if info is None:
        print("Could not check for updates (offline or GitHub unreachable).")
        return 1
    if info.update_available:
        print(f"Update available: v{info.current_version} -> v{info.latest_version}")
        print(f"Download: {info.release_url}")
    else:
        print(f"DeskPilot is up to date (v{info.current_version}).")
    return 0


def cmd_ui(*, port: int = 9420, mode: str = "control", auto_start: bool = False) -> int:
    """Launch the frameless floating DeskPilot pill UI (no terminal required)."""
    ui_lock = SingleInstanceLock(CONFIG_FILE.parent / "deskpilot-ui.lock")
    if not ui_lock.acquire():
        msg = "DeskPilot Pill pehle se chal raha hai (already running)."
        get_app_logger().warning("single_instance_blocked target=ui")
        print(msg, file=sys.stderr, flush=True)
        return 1
    try:
        return _cmd_ui_locked(port=port, mode=mode, auto_start=auto_start)
    finally:
        ui_lock.release()


def _cmd_ui_locked(*, port: int = 9420, mode: str = "control", auto_start: bool = False) -> int:
    active_proc: list[subprocess.Popen[bytes] | None] = [None]

    def _sub_cmd(sub: str) -> list[str]:
        if getattr(sys, "frozen", False):
            return [sys.executable, sub, "--port", str(port), "--mode", mode]
        return [sys.executable, "-m", "deskpilot_win.deskpilot_cli", sub, "--port", str(port), "--mode", mode]

    def _start(on_state: object | None = None, on_msg: object | None = None) -> None:
        if active_proc[0] is not None and active_proc[0].poll() is None:
            return
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        child_env = os.environ.copy()
        child_env["PYTHONUNBUFFERED"] = "1"
        child_env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.Popen(
            _sub_cmd("run"),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=child_env,
            creationflags=creation_flags,
        )
        active_proc[0] = proc

        def _pump() -> None:
            assert proc.stdout is not None
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            with LOG_FILE.open("a", encoding="utf-8") as log_fh:
                for line in proc.stdout:
                    log_fh.write(line)
                    log_fh.flush()
                    s = line.strip()
                    if callable(on_state) and callable(on_msg):
                        if s.startswith("Listening"):
                            on_state("listening")
                        elif "transcribing..." in s:
                            on_state("thinking")
                        elif s.startswith("heard="):
                            raw_h = s.split("=", 1)[1].split(" (lp=", 1)[0].strip().strip("'\"")
                            if raw_h:
                                on_msg(raw_h)
                        elif s.startswith("action_exec=") or s.startswith("direct_tool="):
                            on_state("working")
                            if s.startswith("direct_tool="):
                                on_msg(s.split("=", 1)[1].split(" ", 1)[0])
                        elif s.startswith("agent_says="):
                            on_msg(s.split("=", 1)[1].strip())
                        elif (
                            "'status': 'error'" in s
                            or s.startswith("local_stt_error=")
                            or s.startswith("engine_error=")
                            or "already running" in s
                        ):
                            on_state("error")
                            on_msg(s[:80])

        threading.Thread(target=_pump, daemon=True).start()

    def _stop() -> None:
        proc = active_proc[0]
        if proc is not None and proc.poll() is None:
            kill_process_tree(proc.pid)
        active_proc[0] = None

    atexit.register(_stop)

    def _open_settings() -> None:
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(_sub_cmd("dashboard"), creationflags=creation_flags)

    try:
        return launch_pill_app(_start, _stop, settings_fn=_open_settings, auto_start=auto_start)
    finally:
        _stop()


def cmd_dashboard(*, port: int = 9420, mode: str = "control") -> int:
    """Open the Settings & Launcher GUI; clicking Start Voice Control hides it and opens the top pill."""
    dash_lock = SingleInstanceLock(CONFIG_FILE.parent / "deskpilot-dashboard.lock")
    if not dash_lock.acquire():
        msg = "DeskPilot Dashboard pehle se khula hua hai (already running)."
        get_app_logger().warning("single_instance_blocked target=dashboard")
        print(msg, file=sys.stderr, flush=True)
        return 1

    def _launch_pill() -> None:
        dash_lock.release()
        cmd_ui(port=port, mode=mode, auto_start=True)

    try:
        return DashboardUI(on_start_voice=_launch_pill).run()
    finally:
        dash_lock.release()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="deskpilot", description="DeskPilot single-command Windows assistant")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("setup", help="Run first-time interactive setup wizard")
    sub.add_parser("doctor", help="Check Windows, mic, config, and API key status")
    sub.add_parser("update", help="Check GitHub Releases for a newer DeskPilot version")
    p_rep = sub.add_parser("report", help="Preview redacted last failure report")
    p_rep.add_argument("--send", action="store_true", help="Open prefilled redacted GitHub Issue in browser")
    p_run = sub.add_parser("run", help="Start engine + hands-free voice in one command")
    p_run.add_argument("--port", type=int, default=9420)
    p_run.add_argument("--mode", choices=["simulate", "silent", "control", "coach"], default="control")
    p_run.add_argument("--no-approve-close", action="store_true", help="Require Yes/No confirmation before graceful WM_CLOSE")
    p_ui = sub.add_parser("ui", help="Launch floating top-center DeskPilot pill overlay")
    p_ui.add_argument("--port", type=int, default=9420)
    p_ui.add_argument("--mode", choices=["simulate", "silent", "control", "coach"], default="control")
    p_dash = sub.add_parser("dashboard", help="Open DeskPilot Settings & Launcher UI")
    p_dash.add_argument("--port", type=int, default=9420)
    p_dash.add_argument("--mode", choices=["simulate", "silent", "control", "coach"], default="control")
    args = parser.parse_args(argv)

    if args.command == "setup":
        return cmd_setup()
    if args.command == "doctor":
        return cmd_doctor()
    if args.command == "update":
        return cmd_update()
    if args.command == "report":
        return cmd_report(send=bool(args.send))
    if args.command == "run":
        return cmd_run(port=args.port, mode=args.mode, approve_close=not bool(args.no_approve_close))
    if args.command == "ui":
        return cmd_ui(port=args.port, mode=args.mode)
    if args.command == "dashboard":
        return cmd_dashboard(port=args.port, mode=args.mode)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
