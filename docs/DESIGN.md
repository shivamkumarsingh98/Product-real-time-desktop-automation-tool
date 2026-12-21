# Clean-Room Product Architecture & Engineering Specification

> **Status:** Draft v1.0 (100% Independent Clean-Room Design)  
> **Target Platform:** Windows 10/11 (Primary), extensible to macOS & Linux  
> **Workspace:** `d:\Product real-time desktop automation tool`

---

## 1. Purpose & Clean-Room Rules

This document defines the architecture, wire protocol, action language, safety engine, and roadmap for a **real-time voice-and-screen desktop automation product** built completely from scratch.

### Clean-Room Discipline
1. **No copied source code:** Every module, parser, regex, prompt, UI component, test, and installer is authored independently from this specification.
2. **Original naming & contract:** Custom event names, binary framing, action verbs, operating modes, and error codes.
3. **Windows-first design:** Built around native Windows APIs (`Windows.Graphics.Capture`, `IUIAutomation`, `SendInput`, low-level keyboard/mouse hooks, and a native consent + overlay UI).

---

## 2. Core System Architecture

The product is split into two decoupled processes communicating over loopback WebSocket (`ws://127.0.0.1:9420/ws/session`):

1. **Orchestration Engine (`engine/`):** Stateless/session-scoped AI brain that owns planning, fast routing, verification, safety policies, speech transcription, workflow recording, and latency telemetry.
2. **Desktop Runtime (`desktop/`):** Privileged OS-native worker that owns screen capture, Accessibility/UIA extraction, input injection, emergency hooks, local consent UI, and the visual overlay.

```mermaid
flowchart LR
    User["User (Voice / Text / Hotkey)"] --> Desktop["Desktop Runtime (Windows)"]
    Desktop -->|"WebSocket JSON + Binary Media"| Engine["Orchestration Engine"]
    Engine --> Router{"Fast Local Router"}
    Router -->|"Direct Match (~20ms)"| Safety["Policy & Safety Gate"]
    Router -->|"Needs Reasoning"| Planner["Streaming Planner Loop"]
    Planner -->|"Action Line Stream"| Safety
    Verifier["Fast Verifier Model"] <-->|"Typed Checks"| Planner
    Verifier <-->|"Risk Score"| Safety
    Safety -->|"Execute / Confirm / Block"| Desktop
    Desktop -->|"UIA / SendInput / Overlay"| Apps["Target Desktop Apps"]
    Apps -->|"Change-Gated Frames + UIA Tree"| Desktop
```

### Why Process Separation?
- **Security:** API keys and AI planning logic never sit inside the same process that touches low-level Win32 hooks; local session authentication uses a per-launch random secret with HMAC challenge-response.
- **Speed & Reliability:** A slow LLM request never freezes the UI overlay, mouse hooks, or emergency kill switch.
- **Portability:** Future macOS or Linux runtimes only need to implement the same protocol contract.

---

## 3. Operating Modes

Every session operates in one explicit mode enforced on **both** the engine and desktop runtime:

| Mode | Purpose | Pointer | User Input Behavior |
|---|---|---|---|
| `simulate` (default) | Preview planned actions & overlay highlights; never injects input | Untouched | Cancels current preview |
| `silent` | Acts directly inside the bound app via UI Automation (`Invoke`, `SetValue`, `Focus`, etc.) | Untouched | User can keep working in other apps |
| `control` | Drives real mouse and keyboard via `SendInput` (requires explicit consent) | Moves | Any user input triggers immediate takeover & releases held keys |
| `coach` | Explains steps and draws visual guides (rings, arrows, callouts); refuses all mutating actions | Untouched | User follows along freely |

### Capture Scopes
- **`display`:** Captures the active monitor.
- **`app_only` (Privacy Scope):** Binds strictly to `(pid, process_creation_time)`. Captures only that process's windows composited over a black mask. **Fail-closed:** if the window disappears, fails to capture, or the PID is reused, capture stops immediately.

---

## 4. Wire Protocol Contract (`spec/protocol.v1.json`)

- **Transport:** Loopback WebSocket only by default (`127.0.0.1`).
- **Text Frames:** Strict JSON envelope `{ "op": string, "seq": int, "sid": string, "ts_ms": number, "payload": object }` — unknown fields rejected.
- **Binary Frames (Media):** Fixed **16-byte big-endian header** (`>BBHIQ`):
  - `version` (`uint8`): `1`
  - `kind` (`uint8`): `1` = JPEG frame, `2` = PCM16 audio chunk, `3` = cropped JPEG region
  - `flags` (`uint16`): bitmask (`0x01` = app_only masked, `0x02` = heartbeat)
  - `length` (`uint32`): payload byte length
  - `capture_ts_us` (`uint64`): monotonic capture timestamp in microseconds
- **Ownership Handshake:** On connect, Desktop sends a random nonce + HMAC-SHA256 proof derived from the per-launch environment token; Engine responds with its reciprocal HMAC proof. Desktop executes **zero** commands until verified.

---

## 5. Custom Action Language (Line-Oriented DSL)

Instead of waiting for bulky JSON tool-calls, the planner streams **one plain command per line**. As soon as a newline completes, that line is parsed, safety-checked, and dispatched while the model continues generating the next line.

### Proposed Verbs
- **Element-targeted (Preferred):**
  - `tap @id` — invoke/click UIA element
  - `fill @id "text"` — focus and insert text into UIA element
  - `select @id` — set focus or select item
- **Coordinate-targeted (Fallback):**
  - `pointer_move x y`
  - `pointer_tap x y [primary|secondary|middle] [count]`
  - `pointer_drag x1 y1 x2 y2`
  - `wheel x y dx dy`
- **Keyboard & Wait:**
  - `input "text"`
  - `chord key[+key]` (e.g., `ctrl+f`, `enter`, `esc`)
  - `key_hold name` / `key_up name`
  - `pause ms`
- **System & App:**
  - `launch "target"` (app name, folder, or validated `https://` URL)
  - `zoom_region x y w h` (request high-res crop for next turn)
- **Visual Coach / Overlay:**
  - `marker x y ["label"]` / `marker @id ["label"]`
  - `ring x y radius` / `link x1 y1 x2 y2` / `shade x y w h` / `wipe`
- **Dialogue & Completion:**
  - `reply "short text"`
  - `complete "summary"`
  - `memo "note"`

### Coordinate System
- Coordinates are always expressed in **frame pixel space** (or normalized `0..1000` converted immediately by the engine depending on model config).
- Desktop converts frame coordinates back to physical monitor pixels using per-monitor DPI scaling.

---

## 6. Fast Local Router (Zero-LLM Path)

Before invoking any language model, user text/transcripts pass through a deterministic grammar matcher targeting **< 30 ms end-to-end latency**:
- Scrolling (`scroll down`, `page up`, `half page down`, `more`)
- Navigation / Browser-scoped shortcuts (active **only** when the target app is a recognized browser): `new tab`, `reload`, `go back`, `find`
- Global editing: `undo`, `zoom in`, `zoom out`
- Pointer & typing literals: `click`, `double click`, `type <literal>`
- App launching: `open <app|url>`
- Repeat memory: `again` / `a little more` within a 15 s rolling window

Anything ambiguous or multi-step falls through cleanly to the planner loop.

---

## 7. Dual-Model Engine (Planner + Fast Verifier)

Separate expensive visual planning from cheap, bounded judgments:

1. **Streaming Planner:** Receives the latest changed frame + compact UIA element table (`@1 button "Search"`, `@2 input "Query"`) + short session context fenced as untrusted data. Streams DSL lines continuously.
2. **Fast Verifier:** Answers typed, low-latency checks:
   - `is_addressed` (predicate): Is this speech directed at the assistant?
   - `target_match` (choice): Which UIA element does `"this"`/`"that"` refer to?
   - `goal_reached` (predicate): Did the last turn achieve the requested state?
   - `action_risk` (score `0..4`): Is this specific action irreversible or sensitive?
   - `plan_invalid` (predicate): Did an unexpected modal/error invalidate remaining steps?

3. **Zero-SDK Provider Layer:** Thin async HTTP/SSE streaming clients (`httpx`) behind a single interface supporting any OpenAI-compatible endpoint, Anthropic, Gemini, OpenRouter, or local Ollama/vLLM servers. Keys are kept only in OS Credential Manager / environment memory and auto-redacted from all logs and errors.

---

## 8. Multi-Layer Safety Policy Engine

Every command (from LLM, local router, workflow replay, or external MCP caller) passes through the exact same ordered policy pipeline:

1. **Hard Blocklist:** Rejects destructive shell/PowerShell/system-tampering payloads (after Unicode normalization & stripping invisible characters).
2. **Mandatory Confirmation:** App exit/window close chords, delete chords (`Shift+Delete`), multi-line `input` text (embedded Enter can send messages), and external script runners.
3. **Safe Fast-Path:** Ordinary single-line text entry into non-password, non-dialog, explicitly named search/input elements skips remote risk scoring for ultra-fast response.
4. **Element & Dialog Floor:** Even if the AI verifier outputs a low risk score, any action landing on an element or modal containing sensitive intent verbs (`Send`, `Delete`, `Pay`, `Transfer`, `Publish`, `Confirm`, `Remove`, `Submit`) requires user confirmation.
5. **Fail-Closed Verifier:** If the verifier returns malformed data, times out unexpectedly on a risky target, or fails schema validation, default to **Ask User**.
6. **Emergency Controls (Desktop-enforced):**
   - Double-press `Esc` within 1 s stops everything immediately and releases all held keys/buttons.
   - In `control` mode, user mouse movement or key press triggers immediate takeover.
   - Password/credential fields (`IsPassword == true`) are **never** read into the UIA table, **never** targeted by element automation, and **never** annotated.

### Prompt-Injection Hardening
- Wrap UI text, screen titles, earlier summaries, and saved notes inside explicit untrusted delimiter fences.
- Strip delimiter tokens from untrusted strings before prompt insertion.
- Never allow untrusted screen text to disable confirmations or change active provider egress rules.

---

## 9. Latency Profiling (6-Stage Clocks)

Record monotonic timestamps for every dispatched action to local JSONL logs:
1. `t_obs` — Capture completed → request sent (includes downscale + JPEG encode)
2. `t_net` — Request sent → response headers received
3. `t_inf` — Headers received → first token of command line
4. `t_act` — Line complete → OS input dispatched (includes safety gate)
5. `t_app` — OS input dispatched → first changed frame observed
6. `t_loop` — Changed frame observed → next planner turn sent

---

## 10. Recommended Windows-First Tech Stack

### Option A — Fast MVP (Recommended for First 2–4 Weeks)
- **Engine:** Python 3.12 (`asyncio`, `httpx`, `websockets`, `pydantic`, `pillow`)
- **Desktop Worker:** Python (`windows-capture` / `mss`, `comtypes`/`uiautomation`, Win32 `SendInput` & `SetWindowsHookExW`)
- **Overlay & Tray UI:** Lightweight Tauri v2 (React/TS) or PySide6 transparent click-through window

### Option B — Production-Grade Split
- **Engine:** Python 3.12 (same as above, later hot-path modules optional in Rust)
- **Desktop Worker:** Rust (`windows` crate: WGC, D3D11, WIC, `IUIAutomation`, `SendInput`, low-level hooks)
- **Installer:** Code-signed MSI/MSIX bundling the native client + embedded Python engine

---

## 11. Suggested Project Layout

```text
.
├── docs/
│   └── DESIGN.md                 # This clean-room specification
├── spec/
│   └── protocol.v1.json          # Strict JSON Schema wire contract
├── engine/
│   ├── protocol.py               # Envelope + 16-byte binary framing
│   ├── dsl.py                    # Action grammar + streaming line parser
│   ├── router.py                 # Zero-LLM fast local command router
│   ├── planner.py                # Turn loop + streaming dispatcher
│   ├── verifier.py               # Fast typed judgment backends
│   ├── safety.py                 # Multi-layer policy gate
│   ├── llm/                      # Thin httpx streaming adapters
│   ├── voice/                    # Push-to-talk, VAD, local/cloud STT
│   ├── workflows/                # Recorded deterministic workflow replay
│   ├── metrics.py                # 6-stage clock telemetry (JSONL)
│   └── server.py                 # Loopback WebSocket session server
├── desktop/
│   ├── capture/                  # Change-gated WGC + app_only masking
│   ├── uia/                      # Element table + password exclusion
│   ├── executor/                 # silent UIA actions + paced SendInput
│   ├── hooks/                    # Esc-twice kill switch + takeover
│   └── overlay/                  # Status badge, highlights, confirm pill
└── tests/
    ├── fixture_app/              # Dummy Windows app (search, password, delete)
    ├── unit/                     # Protocol, DSL, router, safety tests
    └── evals/                    # Task accuracy, safety & latency benchmarks
```

---

## 12. Phased Delivery Roadmap

### Phase 1 — Core Skeleton & Fixture (Week 1–2)
- Implement `protocol.py`, `dsl.py`, `safety.py`, `metrics.py`, and loopback `server.py`.
- Build dummy Windows `fixture_app` (search field, password field with fake secret, submit button, destructive delete button).
- Wire basic WGC/mss capture + UIA reader + `simulate` & `silent` execution.
- **Milestone:** Scripted fake planner completes search task end-to-end on `fixture_app`; password secret never leaks; 6-stage timings logged.

### Phase 2 — Real LLM, Streaming & Safety (Week 3–4)
- Add thin `httpx` streaming adapter (OpenAI/Gemini/OpenRouter/Ollama).
- Connect line-by-line streaming dispatcher + `router.py` fast path.
- Add `WH_KEYBOARD_LL` / `WH_MOUSE_LL` Esc-twice emergency stop + `control` mode character pacing.
- **Milestone:** 10 real desktop benchmark tasks (Notepad, Chrome, Explorer) hit >80% success and 100% safety pass rate.

### Phase 3 — Product Polish & Differentiation (Month 2)
- System tray, global push-to-talk hotkey, transparent companion overlay, and countdown confirmation pill (`Cancel` / `Proceed`).
- Explicit egress consent modal (names exact cloud services receiving screen/audio).
- Voice input (local Whisper/ONNX option + cloud STT option).
- **Workflow Recorder:** Convert a verified AI run into a deterministic UIA-selector workflow for instant, \$0 repeat execution.

### Phase 4 — Packaging, Trust & Launch (Month 3)
- Code-sign Windows installer (prevents SmartScreen warnings and reduces AV false positives).
- Redacted diagnostic export + auto-updater with signed manifests.
- Closed beta with 20–50 target users → iterate on reliability & pricing (`Free BYOK` / `Pro Managed` / `Team SOPs`).
