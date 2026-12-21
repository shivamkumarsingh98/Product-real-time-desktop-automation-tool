//! Reserved Linux adapter skeleton for future expansion (PipeWire/X11 + AT-SPI).

use deskpilot_runtime_core::{CaptureScope, ProcessRef, RuntimeError, ScreenCapturer};

/// Placeholder Linux capture adapter validating cross-OS trait portability.
#[derive(Debug, Default)]
pub struct LinuxCapturer;

impl ScreenCapturer for LinuxCapturer {
    fn capture_jpeg(
        &mut self,
        _scope: CaptureScope,
        _bound: Option<&ProcessRef>,
    ) -> Result<Vec<u8>, RuntimeError> {
        Err(RuntimeError::Unsupported(
            "Linux PipeWire/X11 adapter reserved for post-M12 roadmap".into(),
        ))
    }
}
