# DeskPilot (Working Codename)

Clean-room, cross-platform, real-time desktop automation platform built for **Windows**, **macOS**, and extensible future OS targets.

> Every file in this repository is authored independently from our own architecture specification ([MASTER_PLAN.md](docs/MASTER_PLAN.md)). Zero third-party application source code is copied.

## Status: M0–M11 Core Platform Complete (38/38 Offline Tests Passing, Zero Warnings)

- **Contracts (`contracts/`):** Strict JSON Schema wire protocol (`wire-v1.schema.json`), 16-byte binary header spec (`binary-frame.md`), formal action language grammar (`dsl-v1.ebnf`), and shared conformance fixtures.
- **Orchestration Engine (`engine/`):** Zero-dependency Python core implementing:
  - Typed settings (`ExecutionMode`, `CaptureScope`, `Platform`, `CoordinateGrid`)
  - Wire envelope validator, 16-byte binary codec, mutual HMAC-SHA256 handshake & pure-stdlib **RFC 6455 loopback WebSocket server** (`--serve`)
  - Incremental line-streaming DSL parser (`ActionStreamParser`) with `norm1000` scaling and `coach` mode guard
  - Deterministic zero-LLM fast router (scroll, repeat window, browser-scoped shortcuts, safe URL/app launch)
  - Zero-SDK **HTTP/SSE streaming adapters** (`openai`, `openrouter`, `anthropic`, `gemini`, `deepseek`, `ollama`, `lmstudio`, `vllm`, `openai-compatible`, `demo:scripted`), retry deduplication guard (`RetryDedupGuard`), typed `FastVerifier`, and `OfflineHeuristicVerifier`
  - **Egress Policy Guard**, **Consent Ledger** (`session/consent.py`), and **Enterprise Org Policy** (`policy/org_policy.py`)
  - Concurrent streaming `PlannerLoop` + authenticated `SessionCoordinator` + **Full-Duplex Live Session** (`live/coordinator.py` — barge-in, ≤1 fps throttling, AX-first `find`, stop phrases, local-voice lock)
  - Multi-layer safety policy engine (Unicode-normalized POSIX/Windows blocklist, `silent` restricted chords, password-field block, sensitive-word floor, safe text-field fast-path, fail-closed verifier hook, untrusted delimiter fencing)
  - **Voice Pipeline** (`speech/pipeline.py` — energy VAD, utterance segmenter, English+Hinglish stop phrases, strict loopback-only local STT guard)
  - **Per-App Profiles** (`app_profiles/store.py` — scoped untrusted notes, max 10 apps × 5 notes)
  - **MCP Tool Gateway** (`mcp_gateway/server.py` — Bearer-token auth, idle-only mode switch, shared policy & egress gates)
  - **Deterministic Workflow Recorder & Replay** (`workflows/recorder.py` — semantic role+label+word-index, zero secrets/coords saved)
  - **Frame Change Gate** (`capture/change_gate.py` — perceptual thumbnail diff + heartbeat)
  - **Signed Update Manifest Verifier** (`updates/manifest.py` — semver, HTTPS-only, pinned key ID, SHA-256, fail-closed signature hook)
  - **Six-stage monotonic latency clocks**, secret redaction & **tamper-evident SHA-256 hash-chained Audit Logger** (`telemetry/audit.py`)
- **Desktop Apps & Packaging:**
  - `apps/windows/overlay_ui.py` — 7-state companion model, approval countdown pill, secure-region annotation exclusion, and optional `--preview` Tkinter window
  - `apps/macos/` — Clean-room SwiftUI menu-bar shell (`Package.swift` + `DeskPilotApp.swift`)
  - `packaging/README.md` — Windows MSI/MSIX + macOS DMG/Notarization + signed manifest release guide
- **Fixture App (`fixtures/test-app-windows/fixture_app.py`):** Headless + optional Tkinter GUI dummy desktop app (`Search Query`, `Search`, canary `Account Password`, `Delete Item` confirmation).
- **Windows Runtime MVP (`runtime/python_windows/deskpilot_win/`):** Pure-ctypes Win32 client (zero third-party installs!) with DPI awareness, PID+creation-time process identity binding, GDI capture + `app_only` black-canvas masking + BMP/JPEG encoding, `ES_PASSWORD`-safe control inspector, `silent` (`PostMessageW`) & `control` (tagged 15 ms paced `SendInput`) executor, double-`Esc` emergency stop poller, and live WS runner (`--doctor`, `--mode simulate|silent|control|coach`).
- **Native Runtime Workspace (`runtime/`):** Clean-room Rust workspace defining the 8 cross-platform OS adapter traits (`runtime-core`) plus `adapter-windows`, `adapter-macos`, and reserved `adapter-linux` skeletons.
- **Docs & CI:** Master Plan, Security Model, Privacy Matrix, ADR-0001, and cross-OS GitHub Actions matrix.

## Quick Verification

```powershell
# Run all 38 unit, conformance, red-team, E2E, Windows, voice, live, MCP, audit, update, and regression tests
python -W error::ResourceWarning -m unittest discover -s engine/tests -v

# Preview the floating companion overlay UI
python apps/windows/overlay_ui.py --preview

# Read-only Windows display & window doctor
$env:PYTHONPATH = "runtime/python_windows;engine/src"
python -m deskpilot_win.runner --doctor

# Terminal 1: start authenticated local WebSocket engine
$env:DESKPILOT_OWNER_TOKEN = "replace-with-random-32-byte-hex-secret"
$env:PYTHONPATH = "engine/src"
python -m deskpilot_engine --serve --port 9420 --provider demo:scripted

# Terminal 2: connect Windows runtime in safe simulate mode
$env:DESKPILOT_OWNER_TOKEN = "replace-with-random-32-byte-hex-secret"
$env:PYTHONPATH = "runtime/python_windows;engine/src"
python -m deskpilot_win.runner --mode simulate --text "scroll down"

# Open interactive dummy fixture GUI window
python fixtures/test-app-windows/fixture_app.py --gui

# Smoke-test instant router + safety engine
python -m deskpilot_engine --route "Please scroll down 2!" --platform windows --mode silent
```

```powershell
# Once Rust (rustup) is installed locally:
cargo test --manifest-path runtime/Cargo.toml
```

## Documentation

- [docs/MASTER_PLAN.md](docs/MASTER_PLAN.md) — Full M0–M12 roadmap & 17-domain feature matrix
- [docs/DESIGN.md](docs/DESIGN.md) — High-level architecture draft
- [docs/security-model.md](docs/security-model.md) — Threat model & trust boundaries
- [docs/privacy-disclosure.md](docs/privacy-disclosure.md) — Data-flow matrix
- [docs/adr/0001-decoupled-engine-runtime.md](docs/adr/0001-decoupled-engine-runtime.md)
