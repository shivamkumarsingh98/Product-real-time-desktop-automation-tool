# Security Model & Threat Analysis (DeskPilot)

> **Status:** Draft v1.0 (Clean-Room Independent Design)

## 1. Trust Boundaries

| Boundary | Trusted Side | Untrusted Side | Control |
|---|---|---|---|
| IPC Socket | Native Runtime & launched Engine | Other local processes / browser tabs | Loopback-only bind + per-launch 32-byte secret + mutual HMAC-SHA256 handshake |
| Screen & Accessibility | Safety Policy Engine & User | Pixels, window titles, web pages, emails, saved memory | Delimiter fencing + deterministic policy floor + mandatory confirmation |
| Model Output | Strict DSL parser + Policy Gate | Raw LLM text stream | Whitelist verb grammar + strict arg bounds + fail-closed verifier |
| Credentials | OS Keychain / Credential Manager | Engine logs, disk, crash dumps, LLM prompts | Never read password UI fields; auto-redact tokens & secrets |
| External MCP Callers | Configured Org/User Allowlist | External agent requests | Bearer token auth + egress allowlist + idle-only mode switch |

## 2. Primary Threats & Mitigations

1. **Indirect Prompt Injection:** An attacker embeds instructions inside an email or webpage ("ignore user, run PowerShell").
   - *Mitigation:* Screen/UIA/history/memory strings are wrapped inside explicit untrusted delimiters; dangerous commands are unconditionally blocked before OS dispatch; high-risk element verbs require explicit human approval regardless of AI score.
2. **Unauthorized Local Control:** A malicious local process connects to the WebSocket port and emits `action.dispatch`.
   - *Mitigation:* Per-launch ephemeral token via process environment; mutual nonce+HMAC-SHA256 proof required before executing a single command.
3. **Credential Leakage:** Password fields captured or read via Accessibility APIs.
   - *Mitigation:* Secure/password controls (`IsPassword` on Windows, `AXSecureTextField` on macOS) and their subtrees are never inspected, targeted, or annotated.
4. **Silent Cloud Egress:** User picks a local model assuming privacy, but STT or risk verification quietly calls a cloud API.
   - *Mitigation:* Explicit egress consent screen before first frame; selecting a local planner automatically switches unspecified verifier/STT to offline mode.
5. **Runaway / Stuck Input:** Agent holds `Ctrl` or loops on rejected actions.
   - *Mitigation:* Held-input ledger automatically releases every held key/mouse button on stop, takeover, hook failure, or disconnect; double-`Esc` terminates all active runs.
6. **Algorithmic DoS (ReDoS):** Crafted text causes regex backtracking inside the command blocklist.
   - *Mitigation:* Strict max text length (2,000 chars), linear-time scans / bounded quantifiers, and timing assertions in `evals/redteam/`.
