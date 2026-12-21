# ADR-0001: Decoupled Orchestration Engine and Native OS Runtime

- **Status:** Accepted
- **Date:** 2026-12-21

## Context
DeskPilot must execute real-time visual desktop automation safely and smoothly on both **macOS** and **Windows** today, and expand to **Linux** and future OSes without rewriting planning, safety, or AI integrations.

## Decision
Split the product into two cooperating processes over a strictly schema-validated loopback WebSocket (`ws://127.0.0.1:9420/ws/session`) using a 16-byte binary header for media:
1. **`engine/` (Python 3.12+ async):** AI orchestration, fast local router, streaming DSL parser, multi-layer safety policy, speech/ONNX integration, workflow replay, MCP gateway, and latency telemetry.
2. **`runtime/` (Rust workspace + native OS adapters):** Privileged screen capture, Accessibility tree extraction, input injection, global emergency hooks, credential store, and privacy scope enforcement.

## Consequences
- **Positive:** Crashes or slow LLM responses never freeze OS hooks or double-Esc emergency stop; adding a new OS requires implementing only the 8 adapter traits.
- **Negative:** Adds IPC serialization overhead (<1 ms on loopback) and requires managing two build toolchains + bundled Python runtime during packaging.
