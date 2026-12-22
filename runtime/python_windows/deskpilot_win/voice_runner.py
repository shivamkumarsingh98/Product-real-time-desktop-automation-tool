"""Live offline voice-to-desktop runner (WinMM mic -> Local Whisper STT -> DeskPilot Engine)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "engine" / "src"))

from deskpilot_engine.speech import (
    FasterWhisperLocalSTT,
    LocalSttError,
    LoopbackWhisperClient,
    is_stop_command,
    is_voiced_pcm16,
    pcm16_rms,
)

from .mic_winmm import encode_wav_pcm16, mic_device_count, record_pcm16
from .runner import run_session
from .win32_types import is_windows


def speak_offline_windows(text: str) -> None:
    """Optional free offline spoken feedback using built-in Windows SAPI/System.Speech."""
    if not is_windows() or not text.strip():
        return
    safe = text.replace("'", "''")[:200]
    ps_cmd = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.Speak('{safe}')"
    )
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], check=False, timeout=10)
    except Exception:
        pass


def _transcribe(wav_bytes: bytes, *, backend: str, whisper_url: str, model_size: str, language: str) -> str:
    if backend == "whisper-server":
        client = LoopbackWhisperClient(endpoint_url=whisper_url, language=language)
        return client.transcribe_wav(wav_bytes)
    stt = FasterWhisperLocalSTT(model_size=model_size, language=language or None)
    return stt.transcribe_wav(wav_bytes)


def dedupe_repeated_phrase(text: str) -> str:
    """Collapse Whisper base repetition loops like 'close notepad, close notepad' -> 'close notepad'."""
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if len(parts) >= 2:
        first_norm = parts[0].strip(" .!?").lower()
        if all(p.strip(" .!?").lower() == first_norm for p in parts[1:]):
            return parts[0]
    return text


def log_voice_event(*, heard: str, rms: float, rc: int, agent_reply: str = "") -> None:
    """Append local-only voice command outcome metadata (gitignored JSONL) to spot failure hotspots."""
    try:
        log_path = ROOT / "evals" / "results" / "voice_events.jsonl"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": round(time.time(), 2),
            "heard": heard,
            "rms": round(rms, 4),
            "rc": rc,
            "reply": agent_reply[:160],
        }
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="deskpilot-voice", description="100% Offline Local Voice Control")
    parser.add_argument("--test-mic", action="store_true", help="Record 3s from Windows mic and verify audio level")
    parser.add_argument("--wav", default=None, help="Transcribe and run a local WAV file offline")
    parser.add_argument("--seconds", type=float, default=4.0, help="Recording length per voice command (default: 4s)")
    parser.add_argument("--vad-threshold", type=float, default=0.003, help="Mic RMS speech threshold (default: 0.003)")
    parser.add_argument("--backend", choices=["faster-whisper", "whisper-server"], default="whisper-server")
    parser.add_argument("--whisper-url", default="http://127.0.0.1:8178/v1/audio/transcriptions")
    parser.add_argument("--model", default="base", help="faster-whisper model size (tiny/base/small)")
    parser.add_argument("--language", default="", help="Optional ISO language hint (en, hi, auto)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9420)
    parser.add_argument("--mode", choices=["simulate", "silent", "control", "coach"], default="simulate")
    parser.add_argument("--yes", action="store_true", help="Accept listed hosted egress services (e.g. OpenRouter)")
    parser.add_argument("--interactive-approve", action="store_true", help="Ask [y/N] before risky actions like close_app")
    parser.add_argument("--approve-close", action="store_true", help="Auto-approve graceful close_app (WM_CLOSE) without [y/N]")
    parser.add_argument("--hands-free", action="store_true", help="Keep listening continuously without pressing Enter")
    parser.add_argument("--speak", action="store_true", help="Enable free offline Windows TTS reply")
    parser.add_argument("--loop", action="store_true", help="Keep taking voice commands until stop/Ctrl+C")
    args = parser.parse_args(argv)

    if args.test_mic:
        print(f"mic_devices={mic_device_count()}")
        print(f"Recording {args.seconds:.1f}s from default Windows mic — speak now!")
        pcm = record_pcm16(args.seconds)
        rms = pcm16_rms(pcm)
        voiced = is_voiced_pcm16(pcm, threshold=args.vad_threshold)
        out_path = ROOT / "evals" / "results" / "mic_test.wav"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(encode_wav_pcm16(pcm))
        print(f"bytes={len(pcm)} rms={rms:.4f} voiced={voiced} threshold={args.vad_threshold} saved={out_path}")
        return 0

    token = os.environ.get("DESKPILOT_OWNER_TOKEN", "")
    if not token:
        print("DESKPILOT_OWNER_TOKEN env var is required to dispatch voice commands", file=sys.stderr)
        return 2

    # Keep local STT model instance warm across loop turns for fast responses.
    cached_stt: LoopbackWhisperClient | FasterWhisperLocalSTT = (
        LoopbackWhisperClient(endpoint_url=args.whisper_url, language=args.language)
        if args.backend == "whisper-server"
        else FasterWhisperLocalSTT(model_size=args.model, language=args.language or None)
    )

    last_agent_question = ""
    last_question_ts = 0.0

    while True:
        if args.wav:
            wav_path = Path(args.wav)
            if not wav_path.exists():
                print(f"WAV file not found: {wav_path}", file=sys.stderr)
                return 2
            wav_bytes = wav_path.read_bytes()
            with wave.open(str(wav_path), "rb") as wf:
                pcm = wf.readframes(wf.getnframes())
        else:
            if args.loop and not args.hands_free:
                input("Press Enter and speak your command (Ctrl+C to quit)... ")
            print(f"Listening ({args.seconds:.1f}s)...")
            pcm = record_pcm16(args.seconds)
            rms = pcm16_rms(pcm)
            if not is_voiced_pcm16(pcm, threshold=args.vad_threshold):
                if not args.hands_free:
                    print(f"silence detected (rms={rms:.4f} < {args.vad_threshold}) — skipped")
                if not args.loop and not args.hands_free:
                    return 0
                continue
            print(f"captured speech (rms={rms:.4f}) — transcribing...")
            wav_bytes = encode_wav_pcm16(pcm)

        try:
            text = cached_stt.transcribe_wav(wav_bytes)
        except LocalSttError as exc:
            print(f"local_stt_error={exc}", file=sys.stderr)
            return 1

        text = dedupe_repeated_phrase(text)
        print(f"heard={text!r}")
        # Ignore empty or punctuation-only Whisper output (e.g. '.', '...') so we never waste LLM calls.
        cleaned_alpha = "".join(ch for ch in text if ch.isalnum())
        if len(cleaned_alpha) < 2:
            if not args.loop and not args.hands_free:
                return 0
            continue
        if is_stop_command(text):
            print("voice_stop=detected")
            if args.speak:
                speak_offline_windows("Stopped.")
            return 0

        prompt_to_send = text
        # Carry over a recent unanswered question so follow-ups like "Yes" or a song name keep context.
        if last_agent_question and (time.monotonic() - last_question_ts) <= 30.0:
            prompt_to_send = f"{text} (in reply to: {last_agent_question})"
            last_agent_question = ""

        spoke_reply = False
        last_reply = ""

        def _on_reply(msg: str) -> None:
            nonlocal spoke_reply, last_reply
            spoke_reply = True
            last_reply = msg
            if args.speak:
                speak_offline_windows(msg)
                time.sleep(0.35)

        rc = asyncio.run(
            run_session(
                host=args.host,
                port=args.port,
                token=token,
                mode=args.mode,
                scope="display",
                target_app=None,
                prompt=prompt_to_send,
                auto_deny=not args.interactive_approve,
                auto_approve_close=args.approve_close,
                accept_consent=args.yes,
                on_agent_reply=_on_reply,
            )
        )
        if last_reply.strip().endswith("?"):
            last_agent_question = last_reply.strip()[:160]
            last_question_ts = time.monotonic()
        log_voice_event(heard=text, rms=rms, rc=rc, agent_reply=last_reply)
        if args.speak and not spoke_reply:
            if rc == 0:
                speak_offline_windows("Done.")
            elif rc == 3:
                speak_offline_windows("Not supported without an AI model yet.")
            else:
                speak_offline_windows("Could not complete that command.")
            time.sleep(0.35)
        if (not args.loop and not args.hands_free) or args.wav:
            return rc


if __name__ == "__main__":
    raise SystemExit(main())
