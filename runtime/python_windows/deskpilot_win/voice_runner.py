"""Live offline voice-to-desktop runner (WinMM mic -> Local Whisper STT -> DeskPilot Engine)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
import wave
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "engine" / "src"))

from deskpilot_engine.config import Platform
from deskpilot_engine.router import route_instant
from deskpilot_engine.router.actionable_gate import is_actionable_command
from deskpilot_engine.speech import (
    FasterWhisperLocalSTT,
    LocalSttError,
    LoopbackWhisperClient,
    is_stop_command,
    is_voiced_pcm16,
    pcm16_rms,
)

from .app_logging import EVENTS_FILE, get_app_logger
from .groq_stt import GroqWhisperSTT
from .mic_winmm import encode_wav_pcm16, mic_device_count, record_pcm16
from .runner import run_session
from .streaming_mic import calibrate_ambient_floor, record_utterance_streaming
from .tools import (
    OfficeComError,
    YouTubeResolveError,
    apply_window_state,
    excel_select_cell,
    excel_write_cell,
    resolve_youtube_url,
)
from .uia_bridge import UiaBridge
from .win32_types import is_windows

_WIN_STATE_RE = re.compile(
    r"^(?:(?:open|make|go|set)\s+)?(?:(?:it|this|window|app|screen)\s+)?"
    r"(minimize|minimise|maximize|maximise|big\s+screen|full\s*screen|fullscreen|restore|unmaximize|normal\s+screen)\b",
    re.I,
)
_YT_PLAY_RE = re.compile(r"^(?:play\s+(.+?)(?:\s+on\s+youtube)?|search\s+(.+?)\s+on\s+youtube)$", re.I)
_EXCEL_GO_ROW_RE = re.compile(r"^go\s+to\s+row\s+(\d{1,6})$", re.I)
_EXCEL_GO_CELL_RE = re.compile(r"^go\s+to\s+(?:cell\s+)?([a-z]{1,3}\d{1,6})$", re.I)
_EXCEL_WRITE_CELL_RE = re.compile(r"^(?:type|write|put)\s+(.+?)\s+in(?:to)?\s+(?:cell\s+)?([a-z]{1,3}\d{1,6})$", re.I)


def is_low_confidence_stt(avg_logprob: float, no_speech_prob: float) -> bool:
    """Reject noisy low-confidence Whisper decodes before dispatching unintended actions."""
    return no_speech_prob >= 0.75 or avg_logprob < -1.2


def _try_direct_windows_tool(text: str) -> tuple[bool, str]:
    """Handle deterministic local tools directly (ShowWindow, optional Excel COM, optional yt-dlp YouTube)."""
    clean = text.strip().strip(".!?")
    m_win = _WIN_STATE_RE.match(clean)
    if m_win is not None and is_windows():
        raw_act = m_win.group(1).lower()
        if raw_act in {"minimize", "minimise"}:
            act = "minimize"
        elif raw_act in {"restore", "unmaximize", "normal screen"}:
            act = "restore"
        else:
            act = "maximize"
        res = apply_window_state(act)
        if res.ok:
            return True, f"window:{res.action}"

    if is_windows():
        m_row = _EXCEL_GO_ROW_RE.match(clean)
        if m_row is not None:
            try:
                ref = excel_select_cell(f"A{m_row.group(1)}")
                return True, f"excel_select:{ref}"
            except (OfficeComError, ValueError):
                pass
        m_cell = _EXCEL_GO_CELL_RE.match(clean)
        if m_cell is not None:
            try:
                ref = excel_select_cell(m_cell.group(1))
                return True, f"excel_select:{ref}"
            except (OfficeComError, ValueError):
                pass
        m_write = _EXCEL_WRITE_CELL_RE.match(clean)
        if m_write is not None:
            try:
                ref = excel_write_cell(m_write.group(2), m_write.group(1).strip())
                return True, f"excel_write:{ref}"
            except (OfficeComError, ValueError):
                pass

    m_yt = _YT_PLAY_RE.match(clean)
    if m_yt is not None:
        query = (m_yt.group(1) or m_yt.group(2) or "").strip()
        try:
            url = resolve_youtube_url(query)
            webbrowser.open(url)
            return True, f"youtube:{query}"
        except YouTubeResolveError:
            return False, ""
    return False, ""


_YES_WORDS = frozenset({"yes", "yeah", "yep", "yup", "sure", "ok", "okay", "confirm", "allow", "haan", "ha"})
_NO_WORDS = frozenset({"no", "nope", "nah", "cancel", "stop", "deny", "nahi", "na", "mat"})


def parse_yes_no_voice(transcript: str) -> bool:
    """Parse a spoken yes/no confirmation strictly (fail-safe: ambiguous/silence returns False)."""
    tokens = [w.strip(".,!?;:\"'").lower() for w in transcript.split() if w.strip(".,!?;:\"'")]
    if not tokens:
        return False
    if any(t in _NO_WORDS for t in tokens):
        return False
    return any(t in _YES_WORDS for t in tokens)


def _format_voice_confirm_prompt(summary: str) -> str:
    s = summary.strip()
    if s.startswith("close_app "):
        target = s.removeprefix("close_app ").strip().strip('"')
        return f"Close {target}? Say yes or no."
    return "Confirm this action? Say yes or no."


def cap_tts_words(text: str, max_words: int = 20) -> str:
    """Cap spoken TTS feedback to ~20 words so long LLM replies never freeze the mic."""
    words = text.strip().split()
    if len(words) <= max_words:
        return " ".join(words)
    return " ".join(words[:max_words]) + "..."


def speak_offline_windows(text: str, *, blocking: bool = False) -> None:
    """Optional free offline spoken feedback using built-in Windows SAPI (capped length)."""
    if not is_windows() or not text.strip():
        return
    short = cap_tts_words(text, max_words=20)
    safe = short.replace("'", "''").replace("\n", " ")[:180]
    ps_cmd = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.Speak('{safe}')"
    )

    def _run_tts() -> None:
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                check=False,
                timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            pass

    if blocking:
        _run_tts()
    else:
        threading.Thread(target=_run_tts, daemon=True).start()


def _transcribe(wav_bytes: bytes, *, backend: str, whisper_url: str, model_size: str, language: str) -> str:
    if backend == "whisper-server":
        client = LoopbackWhisperClient(endpoint_url=whisper_url, language=language)
        return client.transcribe_wav(wav_bytes)
    stt = FasterWhisperLocalSTT(model_size=model_size, language=language or None)
    return stt.transcribe_wav(wav_bytes)


def dedupe_repeated_phrase(text: str) -> str:
    """Collapse Whisper repetition loops like 'close notepad, close notepad' -> 'close notepad'."""
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if len(parts) >= 2:
        first_norm = parts[0].strip(" .!?").lower()
        if all(p.strip(" .!?").lower() == first_norm for p in parts[1:]):
            return parts[0]
    return text


def is_hallucinated_transcript(text: str, *, max_words: int = 15) -> bool:
    """Reject impossible/looping Whisper outputs (e.g. 100-token 'open, close, open, close')."""
    words = [w.strip(".,!?;:\"'").lower() for w in text.split() if w.strip(".,!?;:\"'")]
    if len(words) > max_words:
        return True
    if len(words) >= 6:
        counts: dict[str, int] = {}
        for w in words:
            counts[w] = counts.get(w, 0) + 1
            if counts[w] >= 5:
                return True
    return False


_RETRY_STOPWORDS = frozenset({"the", "a", "an", "to", "in", "on", "of", "for", "and", "or", "is", "it", "please", "now"})


def is_retry_command(prev_text: str, prev_ts: float, cur_text: str, cur_ts: float, *, window_s: float = 10.0) -> bool:
    """Detect implicit retries: user repeating or expanding a command within ~10 seconds."""
    if not prev_text or cur_ts - prev_ts > window_s or cur_ts < prev_ts:
        return False
    p_norm = " ".join(prev_text.lower().strip(" .!?").split())
    c_norm = " ".join(cur_text.lower().strip(" .!?").split())
    if not p_norm or not c_norm:
        return False
    if p_norm == c_norm:
        return True
    p_words = {w.strip(".,!?;:\"'") for w in p_norm.split() if w.strip(".,!?;:\"'") and w not in _RETRY_STOPWORDS}
    c_words = {w.strip(".,!?;:\"'") for w in c_norm.split() if w.strip(".,!?;:\"'") and w not in _RETRY_STOPWORDS}
    return bool(p_words and c_words and (p_words & c_words))


def log_voice_event(
    *,
    heard: str,
    rms: float,
    rc: int,
    agent_reply: str = "",
    retry: bool = False,
    error_code: str = "",
    events_path: Path | None = None,
) -> None:
    """Append local-only voice command outcome metadata into ~/.deskpilot/logs/voice_events.jsonl."""
    try:
        log_path = events_path or EVENTS_FILE
        log_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": round(time.time(), 2),
            "heard": heard,
            "rms": round(rms, 4),
            "rc": rc,
            "retry": retry,
            "error_code": error_code,
            "reply": agent_reply[:160],
        }
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass
    parser = argparse.ArgumentParser(prog="deskpilot-voice", description="100% Offline Local Voice Control")
    parser.add_argument("--test-mic", action="store_true", help="Record 3s from Windows mic and verify audio level")
    parser.add_argument("--wav", default=None, help="Transcribe and run a local WAV file offline")
    parser.add_argument("--seconds", type=float, default=4.0, help="Recording length per voice command (default: 4s)")
    parser.add_argument("--vad-threshold", type=float, default=0.010, help="Mic RMS speech threshold (default: 0.010)")
    parser.add_argument("--backend", choices=["faster-whisper", "whisper-server", "groq-whisper"], default="whisper-server")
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
    parser.add_argument("--stream-vad", action="store_true", help="Use silence-endpointed streaming recording (no mid-sentence cut)")
    parser.add_argument("--session-id", default="", help="Optional correlation id for app.log entries")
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

    # Keep local STT model AND UIA COM bridge warm across turns (eliminates 2-5s cold PowerShell startup!).
    cached_stt: LoopbackWhisperClient | FasterWhisperLocalSTT | GroqWhisperSTT
    if args.backend == "whisper-server":
        cached_stt = LoopbackWhisperClient(endpoint_url=args.whisper_url, language=args.language)
    elif args.backend == "groq-whisper":
        cached_stt = GroqWhisperSTT(language=args.language)
    else:
        cached_stt = FasterWhisperLocalSTT(model_size=args.model, language=args.language or None)
    warm_uia: UiaBridge | None = UiaBridge() if is_windows() else None
    app_log = get_app_logger()
    session_id = args.session_id.strip() or uuid.uuid4().hex[:8]
    prev_cmd_text = ""
    prev_cmd_ts = 0.0
    last_agent_question = ""
    last_question_ts = 0.0
    effective_vad = args.vad_threshold
    if args.stream_vad and not args.wav and is_windows():
        try:
            amb_rms, cal_vad = calibrate_ambient_floor(seconds=1.0)
            if cal_vad > 0:
                effective_vad = cal_vad
                app_log.info("vad_calibrated id=%s ambient_rms=%.4f threshold=%.4f", session_id, amb_rms, effective_vad)
                print(f"mic_calibrated ambient_rms={amb_rms:.4f} threshold={effective_vad:.4f}", flush=True)
        except Exception as exc:
            app_log.warning("vad_calibration_failed id=%s err=%s", session_id, exc)

    try:
      while True:
        if args.wav:
            wav_path = Path(args.wav)
            if not wav_path.exists():
                print(f"WAV file not found: {wav_path}", file=sys.stderr)
                return 2
            wav_bytes = wav_path.read_bytes()
            with wave.open(str(wav_path), "rb") as wf:
                pcm = wf.readframes(wf.getnframes())
            rms = pcm16_rms(pcm)
        else:
            if args.loop and not args.hands_free:
                input("Press Enter and speak your command (Ctrl+C to quit)... ")
            if args.stream_vad:
                print("Listening (streaming VAD)...", flush=True)
                vad_stats: dict[str, float] = {}
                pcm = record_utterance_streaming(
                    vad_threshold=effective_vad,
                    adaptive=True,
                    stats_out=vad_stats,
                )
                if not pcm:
                    app_log.info(
                        "vad_idle id=%s max_rms=%.4f noise_floor=%.4f threshold=%.4f",
                        session_id,
                        vad_stats.get("max_rms", 0.0),
                        vad_stats.get("noise_floor", 0.0),
                        vad_stats.get("threshold", effective_vad),
                    )
                    continue
                rms = pcm16_rms(pcm)
            else:
                print(f"Listening ({args.seconds:.1f}s)...", flush=True)
                pcm = record_pcm16(args.seconds)
                rms = pcm16_rms(pcm)
                if not is_voiced_pcm16(pcm, threshold=args.vad_threshold):
                    if not args.hands_free:
                        print(f"silence detected (rms={rms:.4f} < {args.vad_threshold}) — skipped", flush=True)
                    if not args.loop and not args.hands_free:
                        return 0
                    continue
            print(f"captured speech (rms={rms:.4f}) — transcribing...", flush=True)
            wav_bytes = encode_wav_pcm16(pcm)

        t_stt0 = time.monotonic()
        avg_lp, no_speech_p = 0.0, 0.0
        try:
            if isinstance(cached_stt, FasterWhisperLocalSTT):
                text, avg_lp, no_speech_p = cached_stt.transcribe_wav_detailed(wav_bytes)
            else:
                text = cached_stt.transcribe_wav(wav_bytes)
        except LocalSttError as exc:
            err_msg = str(exc).replace("\n", " ")[:180]
            print(f"local_stt_error={err_msg}", file=sys.stderr, flush=True)
            app_log.error("stt_error id=%s backend=%s rms=%.4f err=%s", session_id, args.backend, rms, err_msg)
            log_voice_event(heard="", rms=rms, rc=1, error_code="stt_error", agent_reply=f"stt_error:{err_msg[:80]}")
            is_fatal_auth = "HTTP 401" in err_msg or "DESKPILOT_API_KEY is required" in err_msg
            if args.hands_free and not args.wav and not is_fatal_auth:
                time.sleep(1.0)
                continue
            return 1
        stt_ms = round((time.monotonic() - t_stt0) * 1000.0)

        text = dedupe_repeated_phrase(text)
        print(f"heard={text!r} (lp={avg_lp:.2f} ns={no_speech_p:.2f})", flush=True)
        # Ignore empty, punctuation-only, low-confidence, or hallucinated Whisper output.
        cleaned_alpha = "".join(ch for ch in text if ch.isalnum())
        if len(cleaned_alpha) < 2:
            if not args.loop and not args.hands_free:
                return 0
            continue
        if isinstance(cached_stt, FasterWhisperLocalSTT) and is_low_confidence_stt(avg_lp, no_speech_p):
            print("ignored_low_confidence=true", flush=True)
            app_log.info("cmd_done id=%s status=filtered error_code=low_confidence heard=%r rms=%.4f stt_ms=%d", session_id, text[:80], rms, stt_ms)
            log_voice_event(heard=text[:120], rms=rms, rc=2, error_code="low_confidence", agent_reply="low_confidence_filtered")
            if not args.loop and not args.hands_free:
                return 0
            continue
        if is_hallucinated_transcript(text):
            print("ignored_hallucination=true (repeated or too many words for clip)", flush=True)
            app_log.info("cmd_done id=%s status=filtered error_code=hallucination heard=%r rms=%.4f stt_ms=%d", session_id, text[:80], rms, stt_ms)
            log_voice_event(heard=text[:120], rms=rms, rc=2, error_code="hallucination", agent_reply="hallucination_filtered")
            if not args.loop and not args.hands_free:
                return 0
            continue
        if not is_actionable_command(text):
            print("ignored_non_command=true", flush=True)
            app_log.info("cmd_done id=%s status=filtered error_code=non_command heard=%r rms=%.4f stt_ms=%d", session_id, text[:80], rms, stt_ms)
            log_voice_event(heard=text[:120], rms=rms, rc=2, error_code="non_command", agent_reply="non_command_filtered")
            if not args.loop and not args.hands_free:
                return 0
            continue
        now_ts = time.monotonic()
        is_retry = is_retry_command(prev_cmd_text, prev_cmd_ts, text, now_ts)
        prev_cmd_text = text
        prev_cmd_ts = now_ts
        app_log.info(
            "heard=%r id=%s rms=%.4f lp=%.2f ns=%.2f stt_ms=%d retry=%s",
            text,
            session_id,
            rms,
            avg_lp,
            no_speech_p,
            stt_ms,
            str(is_retry).lower(),
        )
        if is_stop_command(text):
            print("voice_stop=detected", flush=True)
            app_log.info("cmd_done id=%s status=ok reason=voice_stop rc=0 stt_ms=%d", session_id, stt_ms)
            if args.speak:
                speak_offline_windows("Stopped.")
            return 0

        # Deterministic local tools: ShowWindow (minimize/maximize/restore) & yt-dlp YouTube play.
        handled, detail = _try_direct_windows_tool(text)
        if handled:
            print(f"direct_tool={detail} stt_ms={stt_ms}", flush=True)
            app_log.info(
                "cmd_done id=%s status=ok source=direct_tool rc=0 stt_ms=%d session_ms=0 total_ms=%d retry=%s detail=%s",
                session_id,
                stt_ms,
                stt_ms,
                str(is_retry).lower(),
                detail,
            )
            log_voice_event(heard=text, rms=rms, rc=0, agent_reply=detail, retry=is_retry)
            if args.speak:
                speak_offline_windows("Done.")
            if (not args.loop and not args.hands_free) or args.wav:
                return 0
            continue

        spoke_reply = False
        last_reply = ""

        def _on_reply(msg: str) -> None:
            nonlocal spoke_reply, last_reply
            spoke_reply = True
            last_reply = msg
            if args.speak:
                # Block mic capture until TTS finishes so DeskPilot never hears its own speaker.
                speak_offline_windows(msg, blocking=True)
                time.sleep(0.35)

        def _on_confirm_voice(summary: str, _reason: str) -> bool:
            if args.wav or not is_windows():
                return False
            question = _format_voice_confirm_prompt(summary)
            print(f"voice_confirm={question}")
            if args.speak:
                speak_offline_windows(question, blocking=True)
                time.sleep(0.25)
            else:
                print("Listening for 'yes' or 'no' (2.5s)...")
            confirm_pcm = record_pcm16(2.5)
            if not is_voiced_pcm16(confirm_pcm, threshold=args.vad_threshold):
                print("voice_confirm_result=no (silence)")
                return False
            confirm_wav = encode_wav_pcm16(confirm_pcm)
            try:
                ans_text = cached_stt.transcribe_wav(confirm_wav)
            except LocalSttError:
                return False
            approved = parse_yes_no_voice(ans_text)
            print(f"voice_confirm_heard={ans_text!r} approved={approved}")
            return approved

        t_sess0 = time.monotonic()
        rc = asyncio.run(
            run_session(
                host=args.host,
                port=args.port,
                token=token,
                mode=args.mode,
                scope="display",
                target_app=None,
                prompt=text,
                auto_deny=not args.interactive_approve,
                auto_approve_close=args.approve_close,
                accept_consent=args.yes,
                on_agent_reply=_on_reply,
                on_confirm_ask=_on_confirm_voice if args.interactive_approve else None,
                shared_uia_bridge=warm_uia,
            )
        )
        sess_ms = round((time.monotonic() - t_sess0) * 1000.0)
        total_ms = stt_ms + sess_ms
        status_label = "ok" if rc == 0 else "error"
        print(f"timing stt_ms={stt_ms} session_ms={sess_ms} total_ms={total_ms}", flush=True)
        app_log.info(
            "cmd_done id=%s status=%s rc=%d stt_ms=%d session_ms=%d total_ms=%d retry=%s",
            session_id,
            status_label,
            rc,
            stt_ms,
            sess_ms,
            total_ms,
            str(is_retry).lower(),
        )
        log_voice_event(heard=text, rms=rms, rc=rc, agent_reply=last_reply, retry=is_retry)
        if args.speak and not spoke_reply:
            if rc == 0:
                speak_offline_windows("Done.", blocking=True)
            elif rc == 3:
                speak_offline_windows("Not supported without an AI model yet.", blocking=True)
            else:
                speak_offline_windows("Could not complete that command.", blocking=True)
            time.sleep(0.35)
        if (not args.loop and not args.hands_free) or args.wav:
            return rc
    finally:
        if warm_uia is not None:
            warm_uia.close()


if __name__ == "__main__":
    raise SystemExit(main())
