# DeskPilot Codebase Verification & Audit Report

> **Audited Against:** `docs/MASTER_PLAN.md` (M0–M12 & 17-Domain Matrix)  
> **Audit Date:** 2026-12-21  
> **Clean-Room Check:** **PASS** (0 references to third-party app code/repos/names outside `MASTER_PLAN.md`)  
> **Syntax Check:** **PASS** (60 / 60 `.py` files compile cleanly, 0 errors)  
> **Current Test Suite:** **33 / 33 PASS** (`0.487s`, with 2 minor `ResourceWarning`s in `test_m2_e2e.py`)

---

## 1. Repository Size Reality Check

| Area | Files | Lines | Status |
|---|---:|---:|---|
| `engine/` (Python src + tests) | 50 | 4,768 | Core logic built & unit-tested; several modules not yet wired together |
| `runtime/python_windows/` | 8 | 939 | Pure-`ctypes` MVP built; missing `tap`/`fill`/UIA COM/async Esc polling |
| `runtime/crates/` (Rust) | 4 | 273 | **Contracts + stubs only** (`cargo`/`rustc` not installed locally) |
| `apps/windows/` | 1 | 119 | Overlay state model + Tkinter preview cycle only |
| `apps/macos/` | 2 | 41 | **Minimal SwiftUI MenuBarExtra placeholder** |
| `fixtures/test-app-windows/` | 1 | 159 | Headless model + Tkinter GUI ready |
| `contracts/` | 4 | 478 | Complete v1 schema, binary spec, EBNF, sample fixtures |
| `docs/` + `packaging/` + CI | 10 | 954 | Specs complete; packaging/CodeQL scripts not built |
| **Total** | **85** | **~7,812** | Strong core foundation; NOT yet production-complete |

---

## 2. Critical Bugs & Integration Gaps Found

| Severity | Finding | Location |
|---|---|---|
| **HIGH** | `ElementItem` schema sets `additionalProperties: false` without `is_password`, yet `fixture_app.py` and `uia_reader.py` emit `is_password` inside `runtime.elements`. | `contracts/wire-v1.schema.json`, `fixtures/test-app-windows/fixture_app.py`, `runtime/python_windows/deskpilot_win/uia_reader.py` |
| **HIGH** | 5 wire payloads lack validators in `codec._validate_payload()`: `RuntimeElements`, `ActionAck`, `ActionReject`, `ApprovalAsk`, `ApprovalAnswer`. | `engine/src/deskpilot_engine/transport/codec.py` |
| **HIGH** | `WindowsExecutor.execute()` does NOT implement `tap`, `fill`, `select`, `pointer_move`, `pointer_drag`, `key_hold`, `key_up`, `pause`, or `launch` — only `input`, `pointer_tap`, `wheel`, `chord`. | `runtime/python_windows/deskpilot_win/input_executor.py` |
| **HIGH** | `SessionCoordinator` does NOT wire in `OrgPolicy`, `ConsentLedger`, `AuditLogger`, `AppProfileStore`, `workflows/recorder.py`, `LiveSessionCoordinator`, `session.mode` switching, or `history_notes`/`app_notes` into `PlannerLoop`. | `engine/src/deskpilot_engine/session/coordinator.py` |
| **HIGH** | `runner.py` polls `Escape` synchronously right before `await peer.recv(timeout=15)`, so double-`Esc` is NOT detected while idle waiting on network; also sends only 1 frame at startup instead of continuous change-gated streaming. | `runtime/python_windows/deskpilot_win/runner.py` |
| **MEDIUM** | `box`, `ellipse`, `step_badge` in `dsl/parser.py` return raw unvalidated `args={"raw_args": rest}`; coordinate `marker X Y "label"` drops the label. | `engine/src/deskpilot_engine/dsl/parser.py` |
| **MEDIUM** | `HttpStreamingProvider` defines `TRANSIENT_STATUSES` & parses `Retry-After` but has **no actual retry loop**. | `engine/src/deskpilot_engine/providers/http_adapters.py` |
| **MEDIUM** | `capture.py` BMP fallback is tagged with `MediaKind.FRAME_JPEG` on the wire, violating `binary-frame.md`. | `runtime/python_windows/deskpilot_win/capture.py` |
| **MEDIUM** | `updates/manifest.py` leaves Ed25519 verification as an abstract callback even though `cryptography` is installed locally. | `engine/src/deskpilot_engine/updates/manifest.py` |
| **LOW** | 2 `ResourceWarning: unclosed <StreamWriter>` messages during `test_m2_e2e.py` teardown. | `engine/tests/test_m2_e2e.py`, `engine/src/deskpilot_engine/transport/ws_server.py` |

---

## 3. Milestone-by-Milestone Audit (`M0` → `M12`)

| Milestone | Status | Verified Present | Missing / Remaining |
|---|---|---|---|
| **M0 — Foundation & CI** | **PARTIAL (55%)** | Monorepo layout, docs, ADR-0001, `pyproject.toml`, `.github/workflows/ci.yml` | `git init`, lockfile with hashes, `ruff`/`mypy`/`pytest`/`coverage` not installed locally, no CodeQL/SCA job |
| **M1 — Protocol & DSL** | **MOSTLY DONE (80%)** | `wire-v1.schema.json`, `binary-frame.md`, `dsl-v1.ebnf`, HMAC handshake, WS server, streaming parser, conformance tests | 5 payload validators missing in `codec.py`; `box`/`ellipse`/`step_badge`/coord `marker` parsing; `is_password` schema mismatch; Rust/Swift contract tests not run |
| **M2 — OS Adapters & Fixtures** | **PARTIAL (40%)** | `runtime-core` Rust traits, Windows pure-`ctypes` MVP (DPI, PID binding, GDI capture, `app_only` mask, `ES_PASSWORD` shield, `SendInput` pacing), Windows FixtureApp | Rust native WGC/D3D11/UIA/WH_KEYBOARD_LL stubs; `tap`/`fill`/`launch` missing in `WindowsExecutor`; concurrent frame + Esc loop in `runner.py`; macOS adapter & FixtureApp not implemented |
| **M3 — Router, Planner & Providers** | **PARTIAL (70%)** | `fast_router.py`, `PlannerLoop`, `RetryDedupGuard`, zero-SDK HTTP/SSE adapters (`openai`/`anthropic`/`gemini`/`openrouter`/`ollama`/etc.), 6-stage `ActionTrace` | Retry loop in `HttpStreamingProvider`; live API test; `press <combo>`/`half page`/`mailto:` in router; `history_notes` wiring; replay table CLI |
| **M4 — Safety, Verifier & Org** | **MOSTLY DONE (75%)** | Ordered policy layers, NFKC/invisible-char normalization, POSIX+Windows blocklist, fail-closed verifier, sensitive floor, fast-path, egress guard, `OrgPolicy`, red-team tests | Wire `OrgPolicy`/`AuditLogger`/`ConsentLedger` into `SessionCoordinator`; hosted verifier adapters (OpenAI/Gemini/structured/local); `control` vs `silent` chord coverage expansion; `evals/redteam/` harness |
| **M5 — Benchmarks & Picker** | **NOT STARTED (0%)** | Mentioned in `MASTER_PLAN.md` | 20+ task eval harness (`evals/accuracy/`), `docs/benchmarks.md`, safe-default model catalog, live `doctor --ping` |
| **M6 — Voice & Local Speech** | **PARTIAL (25%)** | VAD RMS, `UtteranceAccumulator`, English+Hinglish stop detector, loopback-only URL validator | Live mic capture, WAV fixtures, local Whisper HTTP client, on-device ONNX Runtime model manager, cloud STT adapters, push-to-talk hotkey, OS TTS replies |
| **M7 — Live Mode & Grounding** | **PARTIAL (25%)** | `LiveSessionCoordinator` state machine (≤1 fps throttle, AX-first `find`, barge-in, stop phrase, local-voice lock) | Live Gemini Live / OpenAI Realtime WebSocket backends, dedicated visual grounding model fallback, `bench live` |
| **M8 — Native Apps, Overlay & Onboarding** | **PARTIAL (20%)** | `ConsentLedger`, `OverlayStateModel` (7 states, approval pill, secure-region guard), Tkinter preview, macOS 25-line menu-bar shell | Real transparent click-through overlay, Windows tray/popover, onboarding wizard (`readiness.json`), global shortcut recorder, Settings/History/Diagnostic export, consent-gated `control` UI |
| **M9 — Workflows, Profiles & MCP** | **PARTIAL (60%)** | `workflows/recorder.py`, `AppProfileStore`, `McpGateway` logic + Bearer auth helper | Wire all 3 into `SessionCoordinator` + actual stdio/HTTP JSON-RPC server loop for MCP + dedicated pointer grounding client |
| **M10 — Enterprise Hardening** | **PARTIAL (40%)** | `OrgPolicy`, hash-chained `AuditLogger`, secret redaction | CodeQL, `cargo-deny`, `pip-audit`, CycloneDX SBOM, penetration test suite, admin config loader integration |
| **M11 — Packaging & Signed Updates** | **PARTIAL (25%)** | `updates/manifest.py` verifier, `packaging/README.md` | Real Ed25519 verifier using installed `cryptography`, WiX MSI/MSIX build scripts, macOS DMG/notarization scripts, atomic updater + rollback |
| **M12 — Beta & Launch** | **NOT STARTED (0%)** | — | Beta onboarding, opt-in telemetry, EV/OV code signing certs, launch site |

---

## 4. Environment Capabilities Discovered

- **Installed & Ready to Use:** Python `3.14.2`, `uv 0.11.19`, `git`, `node`, **`httpx`**, **`websockets`**, **`Pillow` (PIL)**, **`cryptography`** (so we can implement real Ed25519 manifest signing/verification right now!).
- **Not Installed Locally:** `rustup` (`cargo`/`rustc`), `swift`, `pytest`, `ruff`, `mypy`, `coverage`, `uiautomation`.

---

## 5. Fix Phase Completed (Verified Post-Audit)

All **HIGH**, **MEDIUM**, and **LOW** bugs discovered above have been fixed and re-verified with `-W error::ResourceWarning` (**38 / 38 tests passing, 0 warnings, 0 errors, 61 / 61 `.py` files compile**):

- **Fixed — Wire Password Leak & Missing Validators:** Password controls are now strictly omitted from `runtime.elements` (bounds kept locally in `secure_regions()` for overlay masking); all 5 previously missing payload validators (`runtime.elements`, `action.ack`, `action.reject`, `approval.ask`, `approval.answer`) plus `session.mode` are enforced in `codec.py` (`MISSING_PAYLOAD_VALIDATORS: []`).
- **Fixed — Strict DSL Coach Parsing:** `box`, `ellipse`, `step_badge`, and coordinate `marker X Y "label"` are now strictly parsed and validated (`dsl/parser.py`).
- **Fixed — HTTP/SSE Retry Loop:** `HttpStreamingProvider` now retries transient HTTP statuses (`429`, `500`, `502`, `503`, `504`) and URL/timeout errors honoring `Retry-After` and incrementing `attempt` for `RetryDedupGuard`.
- **Fixed — Full Subsystem Wiring:** `SessionCoordinator` now actively wires `OrgPolicy`, `ConsentLedger`, `AuditLogger`, `AppProfileStore`, `SavedWorkflow` replay (`run <name>`), `session.mode` switching, egress allowlist checks, and rolling fenced `history_notes`.
- **Fixed — Windows Executor, JPEG Integrity & Concurrent Loops:** `WindowsExecutor` now handles `tap`, `fill`, `select`, `pause`, `pointer_move`, `pointer_drag`, `key_hold`, `key_up`, `launch`, `input`, `pointer_tap`, `wheel`, and `chord`. `capture.encode_jpeg()` strictly validates JPEG headers (never mislabels BMP as `FRAME_JPEG`). `runner.py` runs concurrent `asyncio` tasks for double-`Esc` polling, continuous change-gated frame streaming, fail-closed process checks, and explicit egress consent before the first frame.
- **Fixed — Real Ed25519 & MCP Stdio:** `updates/manifest.py` now ships concrete `make_ed25519_verifier()` backed by `cryptography` (tested end-to-end with real keypair signing & tamper rejection); `McpGateway` now exposes `handle_jsonrpc()` and `serve_stdio()`.
- **Fixed — Teardown Warnings:** Eliminated both `StreamWriter` `ResourceWarning`s in `ws_server.py`.

### Remaining Scope (External Toolchains / Later Milestones)
- Native Rust OS adapters (`runtime/crates/adapter-windows`, `adapter-macos`, `adapter-linux`) — requires `rustup`.
- Native macOS app (`apps/macos/`) & macOS FixtureApp — requires macOS + Xcode CLT.
- M5 benchmark eval harness (`evals/accuracy/`), live mic/ONNX speech binaries, live Gemini/OpenAI Realtime WebSocket backends, native transparent click-through Windows overlay/onboarding, and signed MSI/DMG installers.
