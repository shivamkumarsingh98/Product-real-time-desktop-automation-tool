# DeskPilot (Alpha Skeleton / Prototype)

Clean-room, cross-platform desktop automation **alpha prototype** targeting **Windows 10/11** first, with reserved adapter boundaries for **macOS** and **Linux**.

> **Honest Status:** This repository is an **active alpha skeleton** (~9K lines total), NOT a finished production agent yet.
> - **Working on Windows today:** Wire protocol + mutual HMAC handshake (replay-protected + Origin-checked), zero-LLM fast router (`open`, `close_app`, `scroll`, `click` at live cursor, `type`, shortcuts, `open new tab`, instant keys), fuzzy/phonetic STT resolver, **persistent warm Windows UI Automation COM bridge** (`uia_bridge.py` with strict `IsPassword` exclusion), **multi-monitor virtual desktop capture & input**, pure-`ctypes` Windows microphone capture + offline `faster-whisper` / loopback `whisper.cpp` voice control, Whisper confidence gate + hallucination filter, OpenAI-compatible/OpenRouter/Gemini/Anthropic/Ollama SSE streaming with multi-provider failover, safety policy engine, consent ledger, hash-chained audit logger, Ed25519 manifest verifier, unified `deskpilot` CLI (`setup`/`run`/`doctor`/`report`), standalone `DeskPilot-Setup.exe` installer, and 72 unit/E2E tests.
> - **Still in progress / stubs:** Native Rust OS adapters (`runtime/crates/` return `Unsupported`), macOS SwiftUI app (`apps/macos/` is a 25-line menu-bar placeholder), real native tray/overlay GUI (currently Tkinter preview), code signing, and `winget-pkgs` submission.

See [docs/MASTER_PLAN.md](docs/MASTER_PLAN.md), [docs/AUDIT_REPORT.md](docs/AUDIT_REPORT.md), and [packaging/windows/README_DEPLOY.md](packaging/windows/README_DEPLOY.md) for full roadmap and deployment guide.

## Quick Install on Windows (No Python / Git Needed)

### Option 1 — One-Line PowerShell Install
Open **PowerShell** and run:
```powershell
irm https://github.com/shivamkumarsingh98/Product-real-time-desktop-automation-tool/releases/latest/download/install.ps1 | iex
```

### Option 2 — Direct Installer Download
Download **`DeskPilot-Setup.exe`** from the [Latest GitHub Release](https://github.com/shivamkumarsingh98/Product-real-time-desktop-automation-tool/releases/latest) and double-click to install.

*(After submitting to `microsoft/winget-pkgs`, this will also support `winget install DeskPilot`.)*

## Usage (After Install)

Open a **new** CMD or PowerShell window:

```powershell
# 1. First-time setup (API key, Whisper model, mic test, opt-in telemetry)
deskpilot setup

# 2. Start DeskPilot (engine + hands-free voice in one command)
deskpilot run

# Check Windows, microphone, config, and API key status
deskpilot doctor

# Preview redacted last failure report (nothing is sent automatically)
deskpilot report
```

## Uninstall

1. Open **Windows Settings → Apps → Installed apps**
2. Find **DeskPilot** → click **Uninstall**
3. *(Optional)* To remove local config/logs, delete:
   ```powershell
   Remove-Item -Recurse -Force "$env:USERPROFILE\.deskpilot"
   ```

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
