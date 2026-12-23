"""Unified single-command DeskPilot launcher (`deskpilot setup | run | doctor | report`)."""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "engine" / "src"))

from .mic_winmm import mic_device_count, record_pcm16
from .privacy_telemetry import (
    build_redacted_last_failure_report,
    is_telemetry_enabled,
    set_telemetry_enabled,
)
from .runner import run_doctor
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


def cmd_doctor() -> int:
    print(f"os={platform.system()} {platform.version()}")
    print(f"python={sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")
    print(f"mic_devices={mic_device_count()}")
    print(f"config_file={CONFIG_FILE} exists={CONFIG_FILE.exists()}")
    print(f"telemetry_opt_in={is_telemetry_enabled()}")
    key_present = bool(retrieve_api_key("groq") or retrieve_api_key("gemini") or os.environ.get("DESKPILOT_API_KEY"))
    print(f"api_key_configured={key_present}")
    return run_doctor()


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

    model = input("Whisper model size [base (fast, default) / small (more accurate)]: ").strip().lower()
    cfg["whisper_model"] = "small" if model == "small" else "base"

    opt_in = input("Share anonymous failure timings/error codes (NO transcripts/screenshots)? [y/N]: ").strip().lower()
    set_telemetry_enabled(opt_in == "y")
    save_config(cfg)

    if is_windows() and mics > 0:
        do_mic = input("Run 2s microphone test now? [Y/n]: ").strip().lower()
        if do_mic != "n":
            print("Speak now for 2 seconds...")
            pcm = record_pcm16(2.0)
            print(f"Mic test captured {len(pcm)} bytes.")

    print("\nSetup complete! Run: deskpilot run")
    return 0


def cmd_report() -> int:
    events_path = ROOT / "evals" / "results" / "voice_events.jsonl"
    report = build_redacted_last_failure_report(events_path)
    if report is None:
        print("No failed voice event found locally.")
        return 0
    print("=== Redacted Last Failure Report (Preview — Nothing Sent) ===")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


def cmd_run(*, port: int = 9420, mode: str = "control") -> int:
    cfg = load_config()
    token = get_or_create_owner_token()
    provider = str(cfg.get("provider") or DEFAULT_PROVIDER)
    base_url = str(cfg.get("base_url") or DEFAULT_BASE_URL)
    whisper_model = str(cfg.get("whisper_model") or "base")

    env = os.environ.copy()
    env["DESKPILOT_OWNER_TOKEN"] = token
    env["PYTHONPATH"] = f"{ROOT / 'runtime' / 'python_windows'};{ROOT / 'engine' / 'src'}"
    if base_url and provider.startswith("openai-compatible:"):
        env["DESKPILOT_OPENAI_COMPATIBLE_BASE_URL"] = base_url
    key_name = "gemini" if provider.startswith("gemini:") else "groq"
    api_key = retrieve_api_key(key_name)
    if api_key and not env.get("DESKPILOT_API_KEY"):
        env["DESKPILOT_API_KEY"] = api_key

    voice_argv = [
        "--backend",
        "faster-whisper",
        "--model",
        whisper_model,
        "--language",
        "en",
        "--hands-free",
        "--seconds",
        "2.5",
        "--port",
        str(port),
        "--mode",
        mode,
        "--yes",
        "--approve-close",
        "--speak",
    ]
    engine_argv = [
        "--serve",
        "--port",
        str(port),
        "--no-vision",
        "--provider",
        provider,
    ]
    print(f"Starting DeskPilot engine (provider={provider}, port={port})...")

    # When frozen with PyInstaller, run engine inside a background thread so no external Python is required.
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

        t = threading.Thread(target=engine_main, args=(engine_argv,), daemon=True)
        t.start()
        time.sleep(1.0)
        return int(voice_main(voice_argv))

    engine_proc = subprocess.Popen([sys.executable, "-m", "deskpilot_engine", *engine_argv], env=env)
    try:
        time.sleep(1.2)
        if engine_proc.poll() is not None:
            print("Engine exited unexpectedly during startup.", file=sys.stderr)
            return engine_proc.returncode or 1
        return subprocess.call([sys.executable, "-m", "deskpilot_win.voice_runner", *voice_argv], env=env)
    finally:
        if engine_proc.poll() is None:
            engine_proc.terminate()
            try:
                engine_proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                engine_proc.kill()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="deskpilot", description="DeskPilot single-command Windows assistant")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("setup", help="Run first-time interactive setup wizard")
    sub.add_parser("doctor", help="Check Windows, mic, config, and API key status")
    sub.add_parser("report", help="Preview redacted last failure report")
    p_run = sub.add_parser("run", help="Start engine + hands-free voice in one command")
    p_run.add_argument("--port", type=int, default=9420)
    p_run.add_argument("--mode", choices=["simulate", "silent", "control", "coach"], default="control")
    args = parser.parse_args(argv)

    if args.command == "setup":
        return cmd_setup()
    if args.command == "doctor":
        return cmd_doctor()
    if args.command == "report":
        return cmd_report()
    if args.command == "run":
        return cmd_run(port=args.port, mode=args.mode)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
