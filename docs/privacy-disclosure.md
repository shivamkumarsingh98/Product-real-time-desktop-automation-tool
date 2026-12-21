# Privacy & Data-Flow Disclosure Matrix

No screen frames or microphone audio are transmitted until the user explicitly reviews and accepts the active hosted services list.

| Data Type | `display` Scope (Default) | `app_only` Scope (Privacy) | Local-Only Mode |
|---|---|---|---|
| **Screen Frames** | Active monitor, downscaled JPEG | Bound app windows only, rest black-masked; fail-closed on loss | Never leaves device |
| **Accessibility Tree** | Active/target app (no secure fields) | Bound app only (no secure fields) | Never leaves device |
| **Password Fields** | **Never read, never sent, never drawn over** | **Never read, never sent, never drawn over** | **Never read** |
| **Microphone Audio** | Only during push-to-talk (or Live Session) | Same | Local Whisper / ONNX only |
| **API Keys / Tokens** | OS Credential Manager / Keychain; scrubbed from logs | Same | Not required |
| **Telemetry** | Opt-in redacted counts/latencies only | Same | Off |
