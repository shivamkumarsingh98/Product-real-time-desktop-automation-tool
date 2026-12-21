# Packaging & Release Engineering Notes (M11)

## Windows Installer (MSI / MSIX)
- Bundle signed `deskpilot-runtime.exe`, hash-locked embedded Python runtime, and `deskpilot-engine`.
- Sign executable and installer with an EV/OV Code Signing Certificate to avoid SmartScreen warnings and AV false positives.
- Verify artifact SHA-256 against the signed release manifest before swapping binaries; keep previous build for rollback.

## macOS Bundle (DMG / Notarization)
- Build `apps/macos/` with stable local signing identity during development to preserve TCC permissions (`Screen Recording`, `Accessibility`, `Microphone`).
- Production releases: sign with Apple Developer ID + Hardened Runtime + entitlements + `notarytool` stapled ticket.

## Signed Update Manifest Format
Every release publishes a canonical JSON manifest verified by `engine/src/deskpilot_engine/updates/manifest.py`:
`{ "version", "platform", "url", "sha256", "key_id", "signature" }` — HTTPS only, pinned key ID, fail-closed signature check.
