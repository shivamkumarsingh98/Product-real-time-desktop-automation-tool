//! Windows 10/11 native adapter boundary (M2 implementation target).
//!
//! Planned bindings:
//! - Screen capture: Windows.Graphics.Capture + D3D11 staging + WIC JPEG
//! - Accessibility: IUIAutomation cached control-view snapshot (IsPassword excluded)
//! - Execution: UIA patterns (Silent) and paced SendInput (Control)
//! - Hooks: Dedicated-thread WH_KEYBOARD_LL / WH_MOUSE_LL
//! - Vault: Windows Credential Manager

use deskpilot_runtime_core::{CaptureScope, ProcessRef, RuntimeError, ScreenCapturer};

/// Placeholder Windows capture adapter ready for M2 WinRT/Win32 wiring.
#[derive(Debug, Default)]
pub struct WindowsCapturer;

impl ScreenCapturer for WindowsCapturer {
    fn capture_jpeg(
        &mut self,
        _scope: CaptureScope,
        _bound: Option<&ProcessRef>,
    ) -> Result<Vec<u8>, RuntimeError> {
        Err(RuntimeError::Unsupported(
            "Windows Graphics Capture binding scheduled for M2".into(),
        ))
    }
}
