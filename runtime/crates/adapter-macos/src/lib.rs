//! macOS 14+ native adapter boundary (M2 implementation target).
//!
//! Planned bindings:
//! - Screen capture: ScreenCaptureKit (display + single-window + excluded apps)
//! - Accessibility: AXUIElement snapshot (AXSecureTextField excluded)
//! - Execution: AX actions / PID events (Silent) and tagged CGEvent (Control)
//! - Hooks: Listen-only event tap for double-Esc and takeover
//! - Vault: macOS Login Keychain

use deskpilot_runtime_core::{CaptureScope, ProcessRef, RuntimeError, ScreenCapturer};

/// Placeholder macOS capture adapter ready for M2 ScreenCaptureKit wiring.
#[derive(Debug, Default)]
pub struct MacosCapturer;

impl ScreenCapturer for MacosCapturer {
    fn capture_jpeg(
        &mut self,
        _scope: CaptureScope,
        _bound: Option<&ProcessRef>,
    ) -> Result<Vec<u8>, RuntimeError> {
        Err(RuntimeError::Unsupported(
            "macOS ScreenCaptureKit binding scheduled for M2".into(),
        ))
    }
}
