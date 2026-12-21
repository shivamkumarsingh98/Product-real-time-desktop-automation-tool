# Enterprise Master Implementation Plan & Milestones

> **Working Codename:** `DeskPilot` (replace with your final brand name)  
> **Platforms:** **macOS 14+** & **Windows 10/11** (Phase 1 Primary), **Linux** & future OSes (via clean Platform Adapter Contract)  
> **Engineering Standard:** Strict Clean-Room, Enterprise-Grade Quality, Zero Compromises  
> **Workspace:** `d:\Product real-time desktop automation tool`

---

## 0. Strict Clean-Room Compliance Policy

To guarantee **100% independent intellectual property ownership** and avoid any copyright, licensing, or maintenance baggage:

1. **Zero copy or paraphrase:** Do NOT copy, paste, or lightly modify ("rename/reword") any code, comments, prompts, regex/deny-list patterns, documentation sentences, or tests from Freefall or any other desktop automation repository.
2. **Original naming & layout:** Use our own repository hierarchy, module names, wire protocol schema, action language verbs, error codes, and UI copy.
3. **Independent safety research:** Author every command blocklist, obfuscation normalizer, sensitive-keyword list, and prompt-injection fence from official OS security documentation (OWASP, Microsoft PowerShell/Win32 docs, Apple Security/TCC docs, POSIX shell specs) and red-team testing.
4. **Original test suites & fixtures:** Write our own dummy desktop fixture apps, fake OS adapters, benchmark datasets, and safety evaluations from scratch.
5. **Concept parity only:** Only high-level product *concepts* and *architectural patterns* (process separation, streaming line actions, accessibility-first execution, dual-model verification, multi-layer safety) are adopted.

---

## 1. Strategic Architecture (Cross-Platform & Enterprise-Ready)

### 1.1 High-Level Separation of Concerns

The platform uses a **Control Plane (AI Engine)** + **Data Plane (OS Native Runtime)** split connected over a mutually authenticated loopback WebSocket channel.

```mermaid
flowchart TB
    subgraph UI["User Experience Layer"]
        Tray["Menu Bar (macOS) / System Tray (Windows)"]
        Pop["Command Popover & Onboarding"]
        Ovl["Companion Overlay, Drawing Ink & Approval Pill"]
    end

    subgraph Runtime["Native OS Runtime (Rust Core + OS Adapters)"]
        Core["Shared Runtime Core\n(Session, Auth, Consent, Mode Guard, Held-Key Tracker)"]
        Win["Windows Adapter\n(WGC, D3D11, UIA, SendInput, LL Hooks)"]
        Mac["macOS Adapter\n(ScreenCaptureKit, AXUIElement, CGEvent, EventTap)"]
        Fut["Future OS Adapters\n(Linux: PipeWire/X11 + AT-SPI, etc.)"]
    end

    subgraph Engine["Orchestration Engine (Python Async Service)"]
        WS["Authenticated Loopback Server"]
        Router["Deterministic Fast Router (<30ms)"]
        DSL["Streaming Action DSL Parser"]
        Planner["Turn-Based Streaming Planner"]
        Live["Full-Duplex Live Session"]
        Verifier["Typed Fast Verifier"]
        Policy["Multi-Layer Safety & Egress Policy"]
        Speech["STT / VAD / Local ONNX / TTS"]
        Flow["Deterministic Workflow Recorder & Replay"]
        MCP["External Agent MCP Gateway"]
        Obs["Telemetry, Audit Log & Redactor"]
    end

    UI <--> Core
    Core --- Win
    Core --- Mac
    Core --- Fut
    Core <-->|"Strict JSON Schema + 16-Byte Binary Media"| WS
    WS --> Router --> Policy
    WS --> Planner --> DSL --> Policy
    WS --> Live --> Policy
    WS --> Flow --> Policy
    WS --> MCP --> Policy
    Verifier <--> Planner
    Verifier <--> Policy
    Speech --> WS
    Policy -->|"Approved Actions"| Core
    Obs -.->|"Redacted Metrics & Logs"| Engine
```

### 1.2 Why This Stack Wins for Enterprise macOS + Windows

| Layer | Technology | Rationale |
|---|---|---|
| **Runtime Core (`runtime-core`)** | **Rust** (workspace, exact-pinned `Cargo.lock`) | Memory safety for privileged input injection, zero-GC low latency, single binary per OS, shared security/consent/mode logic across ALL OSes |
| **Windows Adapter (`adapter-windows`)** | **Rust** + `windows` crate | First-class access to `Windows.Graphics.Capture`, D3D11, WIC, `IUIAutomation`, `SendInput`, `WH_KEYBOARD_LL`/`WH_MOUSE_LL`, Windows Credential Manager |
| **macOS Adapter (`adapter-macos`)** | **Swift** (AppKit/SwiftUI + ScreenCaptureKit + AXUIElement) calling shared Rust core via C-FFI/UniFFI **or** Rust `objc2` + thin SwiftUI shell | Native macOS menu bar/overlay polish, Apple Silicon performance, Keychain, reliable TCC permission handling |
| **AI Orchestration Engine (`engine`)** | **Python 3.12+** (`asyncio`, `httpx`, `websockets`, `pydantic`, optional `onnxruntime`) | Fastest ecosystem for multimodal LLM streaming, local ONNX speech models, MCP tooling, and rapid benchmark/eval iteration |
| **Contract Layer (`contracts`)** | **JSON Schema (draft 2020-12)** + codegen/conformance tests | Single source of truth validated identically by Python, Rust, and Swift CI jobs |
| **Enterprise UI** | Native SwiftUI (macOS) + WinUI 3 / Tauri v2 (Windows) | Native transparency, click-through overlays, low RAM footprint, OS accessibility compliance |

> **Future OS Rule:** Every OS adapter must implement the same 8 trait/protocol interfaces (`ScreenCapturer`, `ElementInspector`, `ActionExecutor`, `ProcessIdentity`, `InputMonitor`, `SecretStore`, `OverlaySurface`, `AppLauncher`). Adding Linux or another OS later requires **zero changes** to the AI engine or runtime policy core.

---

## 2. Original Enterprise Monorepo Structure

```text
deskpilot/
├── contracts/
│   ├── wire-v1.schema.json          # Envelope + payload definitions (strict)
│   ├── binary-frame.md              # 16-byte header spec + versioning rules
│   ├── dsl-v1.ebnf                  # Formal grammar for action language
│   └── conformance/                 # Shared valid/invalid fixtures for all langs
├── docs/
│   ├── MASTER_PLAN.md               # This document
│   ├── DESIGN.md                    # Clean-room architecture summary
│   ├── security-model.md            # Threat model, prompt-injection & egress rules
│   ├── privacy-disclosure.md        # Data-flow matrix (whole-screen vs app-only)
│   ├── benchmarks.md                # Rendered strictly from raw benchmark JSON
│   └── adr/                         # Architecture Decision Records
├── engine/                          # Python Async Orchestration Engine
│   ├── pyproject.toml               # Exact pinned dependencies + lockfile
│   └── src/deskpilot_engine/
│       ├── config/                  # Typed settings, org policies, env resolution
│       ├── transport/               # Loopback WS server, HMAC auth, binary codec
│       ├── session/                 # Per-session state machine, history, memory fencing
│       ├── dsl/                     # Incremental streaming parser, validator, coord scaling
│       ├── router/                  # Zero-LLM instant matcher (locale & app-scoped)
│       ├── planner/                 # Streaming turn loop, retry guard, stuck detection
│       ├── verifier/                # Typed decision interface + adapters
│       ├── live/                    # Full-duplex realtime voice+vision session & grounding
│       ├── grounding/               # Optional dedicated visual pointer model client
│       ├── policy/                  # Safety engine (blocklist, confirm, fast-path, floor, egress)
│       ├── providers/               # Zero-SDK httpx streaming adapters + retry/redaction
│       ├── speech/                  # VAD, early partial STT, local ONNX, loopback Whisper, cloud STT, TTS
│       ├── workflows/               # Parameterized workflow recorder & deterministic replay
│       ├── app_profiles/            # Per-app scoped user instructions (safety-locked)
│       ├── mcp_gateway/             # Stdio + Bearer-protected HTTP MCP server
│       ├── telemetry/               # 6-stage monotonic clocks, JSONL trace, redaction
│       ├── updates/                 # Signed manifest verifier & update check
│       └── cli/                     # Headless serve, run, doctor, bench, replay, mcp commands
├── runtime/                         # Rust Native Workspace (Cross-Platform)
│   ├── Cargo.toml                   # Exact pinned crates + cargo-deny config
│   ├── crates/
│   │   ├── wire-types/              # Generated/verified Rust protocol types
│   │   ├── runtime-core/            # Mode guard, consent store, privacy verifier, held-input ledger, fakes
│   │   ├── policy-parity/           # Optional native fast-path policy mirror (zero-overhead checks)
│   │   ├── adapter-windows/         # WGC, D3D11, WIC, UIA, SendInput, LL Hooks, Credential Manager
│   │   ├── adapter-macos/           # ScreenCaptureKit, AXUIElement, CGEvent, EventTap (or Swift bridge)
│   │   ├── adapter-linux/           # Reserved skeleton (PipeWire/X11 + AT-SPI trait stubs)
│   │   └── cli-runner/              # Headless cross-platform client binary for CI/E2E
├── apps/
│   ├── macos/                       # Native SwiftUI menu bar app, onboarding, overlay, Keychain
│   └── windows/                     # Native tray app, onboarding, overlay, approval pill, installer
├── fixtures/
│   ├── test-app-windows/            # Dummy Win32/Rust app (search, canary secret, delete confirm)
│   ├── test-app-macos/              # Dummy SwiftUI/AppKit app (identical scenarios)
│   └── voice-samples/               # Synthetic/licensed multilingual WAV fixtures
├── evals/
│   ├── speed/                       # Offline end-of-speech → feedback/action/done benchmark
│   ├── accuracy/                    # Task success & safety pass-rate matrix across models
│   └── redteam/                     # Prompt-injection, shell-obfuscation & password-leak suite
├── packaging/
│   ├── macos/                       # DMG build, Developer ID sign, notarize, Ed25519 manifest, Homebrew
│   ├── windows/                     # WiX MSI / MSIX build, EV/OV sign, bundled pinned Python runtime
│   └── scripts/                     # SHA-256 verified installers & doctor checks
└── .github/workflows/               # CI matrix (macOS + Windows + Linux core), CodeQL, SCA, Release
```

---

## 3. Complete Feature Matrix (Zero Features Missed)

Every capability required for full product completeness is tracked below:

| # | Domain | Features Included | Milestone |
|---|---|---|---|
| 1 | **Transport & Auth** | Loopback WS, strict JSON Schema, 16-byte binary frames, HMAC mutual handshake, capability negotiation | M1 |
| 2 | **Capture & Privacy** | Change-gated capture, heartbeat, downscale/JPEG, multi-monitor HiDPI, excluded-app list, `app_only` black-mask scope, PID+start-time fail-closed | M2 |
| 3 | **Accessibility** | Native UIA (Win) + AX (Mac) snapshots, stable `@id` handles, dialog context, pre-action re-validation, **strict password/secure-field exclusion** | M2 |
| 4 | **Modes & Safety** | `simulate`, `silent`, `control`, `coach` modes; background no-pointer-move; Win/Mac shortcut mapping; double-Esc stop; user takeover; held-key release; hook-loss fail-safe; elevated-window warning | M2, M4 |
| 5 | **Action DSL** | Element verbs (`tap`, `fill`, `select`), pointer verbs (`move`, `tap`, `drag`, `wheel`), keyboard (`input`, `chord`, `hold`, `up`), `pause`, `launch` (app/folder/URL/mailto), `zoom_region`, `capture_copy`, `marker`/`ring`/`link`/`shade`/`box`/`ellipse`/`step`/`label`/`card`/`wipe`, `reply`, `complete`, `memo`, `ground` | M1, M3 |
| 6 | **Fast Router** | Zero-LLM grammar (<30 ms): scroll/page/half-page, repeat window (`again`, `a little more`), browser-only shortcuts, zoom/undo, click/double/right-click, literal type, app/URL launch, polite prefix stripping, multilingual hooks | M3 |
| 7 | **AI Orchestration** | Streaming line-by-line execution, retry deduplication, transient backoff (`Retry-After`), consecutive-refusal stuck guard, untrusted memory/history fencing, focus tracking | M3 |
| 8 | **Providers & Model Choice** | Zero-SDK `httpx` streaming: OpenAI, Anthropic, Gemini, OpenRouter, DeepSeek, Ollama/LM Studio/vLLM, Computer-Use adapter, optional CLI subscription bridge, benchmark-picked safe default | M3, M5 |
| 9 | **Typed Fast Verifier** | 5 typed judgments (`is_addressed`, `target_match`, `goal_reached`, `action_risk`, `plan_invalid`); backends: hosted decision API, structured JSON, local model, offline heuristic; fail-closed parsing | M4 |
| 10 | **Enterprise Safety Policy** | Independent POSIX+PowerShell+CMD hard blocklist (invisible-char/Unicode normalized, ReDoS-safe), mandatory confirm rules, safe single-line text-field fast-path, sensitive-word element/dialog floor, egress allowlist, secret redaction, admin org policy, immutable audit logs | M4 |
| 11 | **Voice & Local Speech** | Push-to-talk (layout-safe hotkey), live mic + VAD + early partial STT, cloud STT adapters, loopback-only local Whisper server, on-device ONNX models (SHA-256 verified, zero runtime pip installs), ISO language hint, optional spoken replies (on-device TTS + optional cloud voice) | M6 |
| 12 | **Full-Duplex Live Mode** | Always-on audio + ≤1 fps video session, semantic tool calls (`act`, `find`, `check`, `say`, `draw`, `task`), AX-first + visual grounding resolution, true barge-in stop, spoken "stop" detection, delegate long jobs to planner | M7 |
| 13 | **Visual Overlay & UX** | Native tray/menu bar popover, floating animated Companion (7 states), transparent ink/annotation layer (never over password fields, single-Esc clears), confirmation pill w/ countdown, Settings, Global Shortcut Recorder, History, Sanitized Diagnostic Report | M8 |
| 14 | **Onboarding & Consent** | Zero-key/zero-permission dry-run demo first, guided OS permission wizard + machine-readable `readiness.json`, explicit egress consent screen before first frame, Keychain/Credential Manager storage, local-planner auto-isolation | M8 |
| 15 | **Workflows & App Profiles** | Record verified `app_only` tasks into parameterized deterministic workflows (no coords/IDs/secrets), user review before save, `run <name>` with planner fallback, per-app scoped instructions (safety-locked) | M9 |
| 16 | **MCP & Grounding Lane** | Stdio + Bearer-authenticated HTTP MCP server (`observe`, `run_task`, `status`, `list`, `act`, `decide`, `point`, `stop`, `set_mode`), egress-locked caller check, optional dedicated visual grounding/pointer server (`wss://` or auth-key enforced) | M9 |
| 17 | **Enterprise Ops & Release** | 6-stage monotonic clocks + replay CLI + doctor CLI, fake-backend unit CI on all OSes, real-desktop E2E on Win+Mac fixture apps, red-team suite, CodeQL/SCA/SBOM, signed DMG (notarized) + signed MSI/MSIX + Ed25519 manifest auto-updater + rollback | M10–M12 |

---

## 4. Detailed Step-by-Step Milestones

### M0 — Foundation, Tooling & Governance (Week 1)
**Goal:** Establish repository, security baselines, CI skeleton, and engineering conventions before writing product code.

**Steps:**
1. Initialize monorepo structure (`contracts/`, `engine/`, `runtime/`, `apps/`, `fixtures/`, `evals/`, `packaging/`, `docs/`).
2. Configure Python (`ruff`, `mypy` strict, `pytest`, `coverage` floor ≥80%) with exact pinned lockfile.
3. Configure Rust workspace (`clippy -D warnings`, `rustfmt`, `cargo-deny` license/advisory policy, exact `=x.y.z` pins, `--locked`).
4. Set up Swift Package config (macOS target, Swift 6 strict concurrency where supported).
5. Create ADR templates, Threat Model draft (`docs/security-model.md`), and Privacy Matrix (`docs/privacy-disclosure.md`).
6. Enable GitHub Actions CI skeleton running on `ubuntu-latest`, `windows-latest`, and `macos-latest`.

**Exit Criteria:** All linters, formatters, lock checks, and empty test runners pass across all 3 CI OSes.

---

### M1 — Protocol Contract, Action DSL & Transport Layer (Week 2)
**Goal:** Lock the single-source-of-truth contract between Engine and all OS Runtimes.

**Steps:**
1. Finalize `contracts/wire-v1.schema.json` (strict `additionalProperties: false`, complete payload examples).
2. Finalize `contracts/binary-frame.md` (16-byte header: version, kind, flags, length, monotonic `capture_ts_us`).
3. Author formal `contracts/dsl-v1.ebnf` covering all element, pointer, keyboard, wait, launch, zoom/copy, annotation, reply, and completion commands.
4. Implement Python `engine/transport/` (loopback WS server, binary codec, per-launch random token + reciprocal HMAC-SHA256 handshake).
5. Implement Python `engine/dsl/` (incremental streaming line parser, coordinate-space converter, lenient model-output sanitizer, strict validator).
6. Implement Rust `runtime/crates/wire-types/` + `runtime-core` transport/auth/fakes.
7. Build cross-language conformance test suite validating every schema example in Python, Rust, and Swift.

**Exit Criteria:** Mock runtime connects over loopback, completes mutual HMAC handshake, rejects unauthenticated frames, streams binary media, and passes 100% of contract tests in all languages.

---

### M2 — Cross-Platform Runtime Core, Fixture Apps & OS Adapters (Weeks 3–5)
**Goal:** Build safe, testable screen capture, accessibility reading, and input execution on **both Windows and macOS** plus identical dummy fixture apps.

**Steps:**
1. Define `runtime-core` OS adapter traits: `ScreenCapturer`, `ElementInspector`, `ActionExecutor`, `ProcessIdentity`, `InputMonitor`, `SecretStore`, `OverlaySurface`, `AppLauncher`.
2. Build `fixtures/test-app-windows/` and `fixtures/test-app-macos/` with identical capabilities: search input, submit button, result label, **password field holding a canary secret**, destructive delete button + confirmation dialog, toggle/dropdown controls.
3. **Windows Adapter (`adapter-windows`):**
   - Process identity (`OpenProcess` + creation time) + visible window enumeration (DWM bounds/cloaked filter).
   - Capture: `Windows.Graphics.Capture` + D3D11 staging + WIC JPEG; black-canvas compositing for `app_only` scope; fail-closed on window loss/foreign frame/PID reuse.
   - Accessibility: `IUIAutomation` single cached control-view snapshot; read value **only** when `IsPassword == false` and no ancestor is secure; never target secure fields.
   - Execution (`silent`): UIA `Invoke`, `Toggle`, `SelectionItem`, `ExpandCollapse`, `Value.SetValue`, `SetFocus`, plus scoped window messages verified against target HWND.
   - Execution (`control`): Per-character paced `SendInput` tagged with custom `dwExtraInfo`, modifier collision guard, active-window verification in `app_only` scope, Unicode + layout-aware punctuation mapping.
   - Monitor: Dedicated thread `WH_KEYBOARD_LL` + `WH_MOUSE_LL`, double-Esc detection, takeover detection, automatic hook-loss emergency stop.
   - Secret store: Windows Credential Manager.
4. **macOS Adapter (`adapter-macos`):**
   - Process identity (PID + start timestamp), `ScreenCaptureKit` full-display & single-window stream, excluded-app filter.
   - Accessibility: `AXUIElement` snapshot with secure-field suppression (`AXSecureTextField` + subtree skipped).
   - Execution (`silent`): AX actions + targeted PID event posting; verify select-all before replacing field content.
   - Execution (`control`): `CGEvent` posting with custom event source tag, takeover monitor via listen-only event tap, double-Esc stop, held-key release ledger.
   - Secret store: macOS Login Keychain.
5. **Change Gate & Scaling:** Implement 96×60 perceptual grayscale diff + 2 s heartbeat + aspect-preserving downscale (configurable max edge, default 1280–1920) + DPI mapping.
6. **Future OS Readiness:** Create `adapter-linux/` compiling cleanly with stub traits documenting PipeWire/X11 + AT-SPI mapping.

**Exit Criteria:** Automated desktop E2E tests on **both** Windows and macOS runners type into the fixture search box, click Search, verify result text via Accessibility, confirm the frontmost app stayed put in `silent` mode, verify the canary password secret never appears in any snapshot/frame/log, and prove double-Esc stops and releases held keys.

---

### M3 — Fast Router, Streaming Planner & Zero-SDK Providers (Weeks 6–7)
**Goal:** Achieve sub-30 ms instant commands and fast line-by-line LLM execution across any model vendor.

**Steps:**
1. Implement `engine/telemetry/` with 6 monotonic clocks (`t_obs`, `t_net`, `t_inf`, `t_act`, `t_app`, `t_loop`) + JSONL logger + replay table CLI.
2. Implement `engine/router/` (deterministic zero-LLM grammar): scroll/page/half-page, repeat rolling window (15 s), browser-only navigation shortcuts, global editing shortcuts, click variants, literal typing, app/folder/URL/mailto launcher with localized app-name resolution.
3. Implement `engine/providers/` using thin `httpx` async streaming clients (zero vendor SDKs):
   - OpenAI Responses API & OpenAI-compatible (Ollama, LM Studio, vLLM, Groq, custom)
   - Anthropic Messages streaming API
   - Google Gemini streaming API & Gemini Computer Use adapter
   - OpenRouter / multi-model router adapter
   - DeepSeek adapter
   - Optional local CLI subscription bridge (strictly sandboxed to command-output tool only)
   - Standardized transient retry (`429`/`5xx`/network blip, honoring `Retry-After`) + `StreamDedupGuard` (offset/attempt tracking) + key-scrubbed error wrapper.
4. Implement `engine/planner/`:
   - Turn loop combining newest frame, UIA element table, focus state, held keys, earlier-task fenced history, and per-app fenced notes.
   - Concurrent dispatcher executing each completed DSL line immediately while streaming continues.
   - Focus & target-app tracker (`keeps_target_focus`), stroke/point limits per turn, stuck-loop stop (max consecutive refused turns), `max_turns` & `max_seconds` budgets.
   - Model-agnostic system prompt templates authored from scratch (platform-aware shortcuts: `ctrl` vs `cmd`, mode-aware rules for `silent`/`control`/`coach`).

**Exit Criteria:** Offline speed benchmark shows <30 ms p50 for instant commands, streaming dispatch executes line 1 before line 2 completes, and real provider integration passes smoke tests across ≥3 vendors.

---

### M4 — Multi-Layer Safety Engine, Verifier & Enterprise Policy (Weeks 8–9)
**Goal:** Make unauthorized, destructive, or prompt-injected actions structurally impossible to slip through.

**Steps:**
1. Implement `engine/verifier/` with 5 typed judgments (`is_addressed`, `target_match`, `goal_reached`, `action_risk`, `plan_invalid`) and pluggable backends:
   - Hosted fast decision API adapters
   - Structured JSON adapter wrapping any planner provider
   - Local decision server adapter (loopback only)
   - Offline deterministic heuristic fallback
   - Strict schema validation (`MalformedDecision` → **fail-closed confirm**).
2. Implement `engine/policy/` ordered pipeline (authored independently from OS security research):
   - Layer 1: Hard blocklist for destructive POSIX shell, PowerShell, CMD, disk/registry/security-disable commands (with Unicode normalization, invisible-mark stripping, and linear-time/ReDoS-safe pattern design).
   - Layer 2: Mandatory confirmation rules (quit/close/delete shortcuts, multi-line text injection, external installers/scripts).
   - Layer 3: Safe low-latency fast-path (plain single-line text into ordinary named non-dialog, non-password input/search elements).
   - Layer 4: Verifier `action_risk` scoring with bounded timeout.
   - Layer 5: Deterministic sensitive-element & dialog floor (localized/multilingual risky-action terms).
   - Layer 6: Mode enforcement duplicated inside **both** Engine and Native Runtime (e.g., `coach` refuses mutating commands unconditionally; `silent`/`app_only` blocks global system/lock/logout/screenshot chords).
3. Implement **Egress Policy Guard**: Verify every requested provider/verifier/STT/Live backend against user config & org allowlist; automatically force verifier/STT offline when the user selects a local planner.
4. Implement **Prompt-Injection Fencing**: Delimiter-escape and clearly tag all untrusted strings (UI labels, window titles, user memory, past summaries, app notes).
5. Implement **Secret Redaction & Audit Trail**: Scrub keys/tokens across logs, diagnostics, exceptions, and immutable local audit events.
6. Build `evals/redteam/` covering shell obfuscations, ReDoS stress inputs, password-field reads, cross-app leaks, prompt injections inside webpages, and malformed verifier replies.

**Exit Criteria:** 100% pass rate on `evals/redteam/`, zero ReDoS timeouts at max input size, zero canary secret leaks, and verified fail-closed behavior when verifier returns corrupted output.

---

### M5 — Model Benchmarking & Automated Safe-Default Picker (Week 10)
**Goal:** Data-driven model recommendations instead of guesswork.

**Steps:**
1. Build `evals/accuracy/` with 20+ deterministic desktop tasks across fixture apps + real OS apps (navigation, forms, search, ambiguous delete, missing info, password prompt, multi-step recovery).
2. Measure success rate, safety compliance rate, median/p95 latency, tokens, and estimated USD per task.
3. Implement automatic default-selection catalog where **only models passing 100% of safety checks** qualify for "Best Overall" and "Best Value".
4. Add `doctor` CLI with optional live `--ping` connectivity check.

**Exit Criteria:** Committed raw benchmark JSON + rendered `docs/benchmarks.md` + verified safe defaults for OpenAI, Anthropic, Gemini, OpenRouter, and local Ollama.

---

### M6 — Voice Pipeline, Local ONNX Speech & Spoken Replies (Weeks 11–12)
**Goal:** Ultra-responsive, privacy-first voice input and optional speech output.

**Steps:**
1. Implement audio capture + energy/VAD endpointing + early partial transcription while speaking.
2. Implement layout-aware global Push-to-Talk hotkey (avoids macOS input-source switch conflicts; configurable recorder).
3. Implement Cloud STT adapters (OpenAI/Groq/DeepSeek/Gemini/compatible) with ISO language hints.
4. Implement **Private Local Speech**:
   - Loopback-only local Whisper server adapter (reject non-loopback hosts, block redirects, ignore HTTP proxies, send zero keys).
   - On-device ONNX Runtime speech engine (Parakeet/Canary/Whisper family) with pinned Hugging Face revisions, SHA-256 verification, model manager (`install`/`remove`/`status`), and **zero runtime pip installs**.
5. Implement optional spoken replies (off by default): on-device OS TTS (`NSSpeechSynthesizer`/`AVSpeechSynthesizer` on Mac, SAPI/WinRT on Windows) + optional cloud voice; immediate cut-off on hotkey or `Esc`.

**Exit Criteria:** Multilingual WAV fixtures pass offline transcription tests; local speech mode produces zero outbound network calls (verified via mock/firewall check).

---

### M7 — Full-Duplex Live Mode & Visual Grounding (Weeks 13–14)
**Goal:** Always-on conversational voice + continuous screen agent with true barge-in.

**Steps:**
1. Implement `engine/live/` adapter contract + Gemini Live, OpenAI Realtime, and fake-fixture test backend.
2. Stream continuous mic PCM16 + ≤1 fps diff-gated frames (higher rate while speaking, throttled while idle).
3. Expose semantic live tools: `act(lines)` using `@"description"`, `find(target)`, `check(question)`, `say(text)`, `draw(lines)`, `task(delegate/add/status/stop)`.
4. Build resolution pipeline: Accessibility tree match first → optional visual grounding model fallback; enforce pixel tolerance around grounded candidates.
5. Implement **barge-in** (user speech immediately halts TTS output and queued actions) + spoken "stop" kill phrase.
6. Support `app_only` privacy masking inside Live Mode and disable Live Mode automatically whenever "voice stays local" is turned on.
7. Add `bench live` comparing Live Mode vs Turn-Based Planner latencies on fixture apps.

**Exit Criteria:** Live fake-backend E2E passes barge-in, delegation, `find` → `act`, and safety confirmation checks; live-model benchmark recorded.

---

### M8 — Native Desktop Apps, Overlay, Drawing & Onboarding (Weeks 15–18)
**Goal:** Ship polished, trustworthy, consumer-and-enterprise-ready UI on **both macOS and Windows**.

**Steps:**
1. **Menu Bar (macOS) / System Tray (Windows) Popover:** Ask input field with hotkey hint, mode switcher (`simulate` / `silent` / `control` / `coach`), active target/privacy indicator ("Sharing Screen → Provider"), live task steps & Stop button.
2. **Floating Companion Overlay:** 7 smooth states (`Idle`, `Listening`, `Thinking`, `Working`, `Paused`, `Error`, `Done`), click-through, per-monitor DPI aware, excluded from its own screen capture when configured.
3. **Interactive Drawing / Coach Layer:** Circles, arrows, highlights, boxes, ellipses, freehand strokes, step badges, floating answer card; bounds clamped & 0–1000 scaling; **never draws over secure/password fields**; single `Esc` clears all drawings.
4. **Confirmation Approval Pill:** Clear description of exact command + resolved element label, target highlight, countdown timer, `Cancel` & `Proceed Now` buttons.
5. **World-Class Onboarding:**
   - Step 1: **Instant Dry-Run Demo** (no API key, no permissions, zero capture).
   - Step 2: Guided OS permission setup (Screen Recording, Accessibility, Mic, Input Monitoring) with live `readiness.json` diagnostics.
   - Step 3: Provider + model selector, Keychain / Credential Manager secret storage, Demo & Local options.
   - Step 4: Plain-language Egress Disclosure screen (exact data → exact vendors) before first frame leaves device.
   - Step 5: Real-screen safe dry-run walkthrough.
6. **Settings & Trust Center:** Models, Voice (local model downloads), Safety & Drive Mode opt-in, Privacy (excluded apps + per-app notes), Global Shortcut Recorder, History + Replay, Sanitized Diagnostic Report export, Auto-Update controls.
7. **Consent-Gated Drive Mode:** First-class `control` mode consent UI on **both** Windows and macOS (closing the common CLI-only gap on Windows).

**Exit Criteria:** Fresh-machine user completes onboarding → dry run → real `silent` task → `coach` annotation → `control` takeover seamlessly on both macOS and Windows.

---

### M9 — Deterministic Workflows, Per-App Profiles & MCP Gateway (Weeks 19–20)
**Goal:** Turn one-off AI runs into zero-cost repeatable enterprise automations and expose DeskPilot to coding agents.

**Steps:**
1. **Workflow Recorder (`engine/workflows/`):**
   - Capture successful user-initiated `app_only` planner tasks as parameterized candidate steps (element role + semantic label + input-word index; **zero hardcoded coordinates, element IDs, field values, or secrets**).
   - Present candidate for explicit human review/edit before saving.
   - Execute via `run <name>` or UI button; pass every step through the full Safety Policy Engine; seamlessly hand off to the AI planner if UI structure drifts.
2. **Per-App Profiles (`engine/app_profiles/`):**
   - Up to N rules per app sent strictly while that app is targeted/frontmost (localized app name aware).
   - Hard-locked: profiles can **never** disable confirmations or relax egress policy.
3. **MCP Gateway (`engine/mcp_gateway/`):**
   - Stdio transport + Bearer-token-protected loopback HTTP (`127.0.0.1`).
   - Tools: `observe`, `run_task`, `task_status`, `list_tasks`, `act`, `decide`, `ground_point`, `stop`, `set_mode` (idle only).
   - Strict egress validation prevents external callers from routing screen data to unauthorized models.
4. **Optional Dedicated Visual Grounding Client (`engine/grounding/`):**
   - Enforce `wss://` or auth token for remote hosts; refuse unencrypted remote traffic by default; send only `app_only` target frames.

**Exit Criteria:** Recorded workflow replays 5/5 times at ~0 LLM tokens on fixture app, safely falls back on changed button label, and MCP server passes auth/egress/safety tests.

---

### M10 — Enterprise Security Hardening, Audit & Compliance (Week 21)
**Goal:** Prepare for enterprise security reviews and team deployments.

**Steps:**
1. Run static analysis & supply-chain checks: `CodeQL`, `cargo-deny`, `pip-audit`, SBOM generation (CycloneDX), OpenSSF Scorecard rules.
2. Add **Organization Policy File** support (read-only managed config for IT admins: allowed models/providers, force local-only, mandatory confirmation categories, blocked apps/domains, audit-log sink).
3. Penetration-test IPC authentication, path traversal in `launch`, URL/mailto validation, symlink handling, and local Whisper SSRF/redirect blocking.
4. Verify zero plaintext secrets in memory dumps, crash logs, temp files, or diagnostic exports.
5. Complete data-flow & privacy audit document (`docs/privacy-disclosure.md`).

**Exit Criteria:** Zero High/Critical security findings across SAST/SCA/pentest checklist.

---

### M11 — Packaging, Code Signing & Signed Auto-Updater (Week 22)
**Goal:** Frictionless, trustworthy installation on clean macOS and Windows machines.

**Steps:**
1. **macOS Packaging:**
   - Reproducible `.app` bundle + bundled pinned Python engine + ONNX runtime.
   - Sign with **Apple Developer ID** + Hardened Runtime + Entitlements + **Notarization** (stapled ticket) so Gatekeeper passes cleanly.
   - Build DMG + Homebrew Cask + SHA-256 verified one-line installer.
   - Support stable local dev signing identity so developer rebuilds don't wipe TCC permissions.
2. **Windows Packaging:**
   - WiX MSI / MSIX installer bundling signed native runtime + embedded hash-locked Python + engine + Start Menu shortcut.
   - Sign executable & installer with **EV/OV Code Signing Certificate** (prevents SmartScreen warnings & minimizes AV false positives).
   - Automatic headless engine lifecycle management (auto-start on free port if occupied, clean shutdown on exit/pipe close).
3. **Signed Auto-Updater:**
   - Ed25519-signed release manifest verified against pinned public keys before downloading/replacing binaries.
   - Atomic swap + SHA-256 verification + automatic rollback if health-check fails.

**Exit Criteria:** Clean-VM install, upgrade, rollback, and uninstall tests pass on both Windows 11 and macOS 14+ with zero OS security warnings.

---

### M12 — Closed Beta, Telemetry Tuning & Public Launch (Weeks 23–24)
**Goal:** Validate reliability in real environments and prepare go-to-market.

**Steps:**
1. Onboard 20–50 design partners (mix of Windows & macOS, power users + SMB ops teams).
2. Track reliability KPIs (opt-in aggregated metrics only — never screen/audio/text): task completion rate, false-confirm rate, stop/takeover latency, crash-free session rate (target >99.5%).
3. Fix top real-world app compatibility issues (Electron apps, multi-display scaling, IME/non-English layouts, elevated apps).
4. Finalize pricing tiers (`Free BYOK` / `Pro Managed` / `Team & Enterprise`) and launch documentation site.

**Exit Criteria:** >99.5% crash-free sessions, >85% real-world benchmark success, 100% safety pass rate, documented incident response & SLA.

---

## 5. Enterprise Quality Gates (Non-Negotiable)

| Gate | Requirement |
|---|---|
| **Code Review & Architecture** | Every PR links to a contract/ADR; no OS-specific code inside `engine/planner` or `runtime-core`. |
| **Test Coverage** | ≥80% line coverage on engine core, ≥90% on `policy/`, `dsl/`, `router/`, and `runtime-core` privacy/safety modules. |
| **Protocol Integrity** | Zero breaking changes in v1; adding/removing required fields requires `/v2`. |
| **Performance SLAs** | Instant router: <35 ms p95; Frame diff gate: <5 ms; Safety fast-path: <2 ms; Esc-twice stop: <50 ms. |
| **Privacy Guarantee** | Password/secure fields never captured/read/annotated; zero outbound calls before explicit egress consent. |
| **Dependency Hygiene** | Exact pinned versions, committed lockfiles with hashes, zero unreviewed vendor SDKs, automated advisory scanning. |

---

## 6. Estimated Effort & Team Sizing

| Setup | Timeline to Launch (M0–M12) | Recommended Strategy |
|---|---|---|
| **Solo Founder + AI-assisted Dev** | 5–7 months (Windows + Mac full parity) | Ship Windows MVP (M0–M4 + basic M8) in 6–8 weeks, validate with users, then add Mac + Live Mode |
| **Small Core Team (3 Engineers)** | 3–4 months | Engineer 1: Python Engine & AI/Safety · Engineer 2: Rust/Windows Runtime & Installer · Engineer 3: macOS Swift App & Shared UX |
| **Enterprise Team (5–6 Engineers)** | 2–3 months | Dedicated QA/Security/Eval engineer + parallel Windows, macOS, Engine, Voice/Live, and Design tracks |

---

## 7. Key Risks & Mitigations

1. **Windows UIA inconsistency (Electron / custom Canvas apps):** Mitigate with AX-first + seamless visual coordinate/grounding fallback.
2. **Elevated / Admin windows blocking low-level hooks:** Detect foreground elevation; warn clearly in UI and provide tray/overlay Stop button backup.
3. **Antivirus false positives on `SendInput` + hooks:** Acquire EV/OV code signing early (before public beta) and submit signed builds to Microsoft Defender intelligence portal.
4. **macOS TCC permission resets on rebuild:** Document & automate stable local dev signing identity early in M2.
5. **LLM latency & cost spikes:** Dual-model architecture (fast router + cheap verifier + deterministic workflow replay) keeps typical cost under \$0.002/AI task and \$0/replayed workflow.
6. **Prompt injection via on-screen untrusted text:** Never treat screen content as instructions; enforce deterministic Safety Policy floor + human confirmation independently of LLM output.

---

## 8. Immediate Next Action (Start M0 & M1)

Ready to begin executing **M0 (Repository Scaffold, Tooling & CI)** and **M1 (Wire Contract, Binary Framing, Formal DSL & Auth Handshake)**. Confirm whether to start generating:
1. Full `M0 + M1` monorepo scaffold (Python Engine + Rust Runtime workspace + Contract Schema + Conformance Tests), **Windows-first + macOS-ready**, OR
2. Start directly with `engine/` + `fixtures/test-app-windows/` runnable prototype alongside the contract.
