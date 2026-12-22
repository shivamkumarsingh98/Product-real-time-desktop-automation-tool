# DeskPilot (Alpha Skeleton / Prototype)

Clean-room, cross-platform desktop automation **alpha prototype** targeting **Windows 10/11** first, with reserved adapter boundaries for **macOS** and **Linux**.

> **Honest Status:** This repository is an **active alpha skeleton** (~9K lines total), NOT a finished production agent yet.
> - **Working on Windows today:** Wire protocol + mutual HMAC handshake (replay-protected + Origin-checked), zero-LLM fast router (`open`, `close_app`, `scroll`, `click` at live cursor, `type`, shortcuts), **persistent Windows UI Automation COM bridge** (`uia_bridge.py` with `InvokePattern`, `ValuePattern.SetValue`, `TogglePattern`, `SelectionItemPattern`, `ExpandCollapsePattern`, `SetFocus`, strict `IsPassword` exclusion), **multi-monitor virtual desktop capture & input** (`displays.py`, `MOUSEEVENTF_VIRTUALDESK`), pure-`ctypes` Windows microphone capture + offline `faster-whisper` / loopback `whisper.cpp` voice control, OpenAI-compatible/OpenRouter/Gemini/Anthropic/Ollama SSE streaming (with local vision `needs_vision` frame support), safety policy engine, consent ledger, hash-chained audit logger, Ed25519 manifest verifier, and 57 unit/E2E tests.
> - **Still in progress / stubs:** Native Rust OS adapters (`runtime/crates/` return `Unsupported`), macOS SwiftUI app (`apps/macos/` is a 25-line menu-bar placeholder), real native tray/overlay GUI (currently Tkinter preview), and signed installers.

See [docs/MASTER_PLAN.md](docs/MASTER_PLAN.md) and [docs/AUDIT_REPORT.md](docs/AUDIT_REPORT.md) for full roadmap and audit history.

## Dependencies

Core protocol/router/safety modules use Python stdlib (`>=3.11`). Optional extras declared in `engine/pyproject.toml`:
- `vision`: `pillow` (JPEG screen encoding)
- `voice`: `faster-whisper`, `numpy` (offline local STT)
- `crypto`: `cryptography` (Ed25519 manifest signature verification)

> **Privacy Note:** Never commit or zip `.venv-voice/` or local voice recordings (`evals/results/mic_test.wav`). Both are excluded in `.gitignore`.

## Quick Verification

```powershell
# Run all unit, conformance, E2E, red-team, voice, and review-fix regression tests
python -W error::ResourceWarning -m unittest discover -s engine/tests -v

# Run offline M5 benchmark harness
python evals/accuracy/run_bench.py

# Read-only Windows display/window check
$env:PYTHONPATH = "runtime/python_windows;engine/src"
python -m deskpilot_win.runner --doctor
```
# Product-real-time-desktop-automation-tool
