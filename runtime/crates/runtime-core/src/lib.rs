//! Shared cross-platform runtime contracts, mode guards, and held-input tracking.
//!
//! Every OS adapter (Windows, macOS, Linux, or future platforms) implements these
//! traits so the orchestration engine and safety rules stay 100% OS-independent.

use std::collections::BTreeSet;

/// Active session execution mode enforced independently by engine and runtime.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ExecutionMode {
    /// Preview actions without injecting OS events.
    Simulate,
    /// Act inside bound target via accessibility without moving user pointer.
    Silent,
    /// Drive real pointer and keyboard with explicit consent and takeover.
    Control,
    /// Explain and annotate screen only; refuses all mutating actions.
    Coach,
}

/// Capture visibility scope.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CaptureScope {
    /// Entire active display.
    Display,
    /// Bound process windows only, composited on black; fail-closed on loss.
    AppOnly,
}

/// Stable OS process identity protecting against PID reuse.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ProcessRef {
    /// Operating system process identifier.
    pub pid: u32,
    /// Monotonic or epoch process creation timestamp.
    pub start_time_ns: u64,
    /// Human-readable executable or bundle name.
    pub app_name: String,
}

/// Sanitized UI element metadata (password values are never included).
#[derive(Debug, Clone, PartialEq)]
pub struct UiElement {
    /// Snapshot-scoped handle referenced as `@id` in the DSL.
    pub id: u32,
    /// Normalized element role (e.g., button, textfield, searchfield).
    pub role: String,
    /// Visible label or title.
    pub name: String,
    /// Screen-space bounding rectangle `[x, y, width, height]`.
    pub bounds: [f32; 4],
    /// Whether the element accepts interaction.
    pub enabled: bool,
    /// Whether the element currently holds keyboard focus.
    pub focused: bool,
    /// True if the element is a secure/password field (must never be targeted).
    pub is_secure: bool,
}

/// Structured runtime error returned across all OS adapters.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum RuntimeError {
    /// Verb is forbidden in the current execution mode (e.g. mutating in Coach).
    ModeForbidden(String),
    /// Attempted to access or target a password/credential field.
    SecureFieldBlocked,
    /// Single-app privacy scope lost its target window or detected PID reuse.
    ScopeViolation(String),
    /// Platform capability is not implemented yet.
    Unsupported(String),
    /// OS rejected the operation (e.g. missing permissions or elevation).
    OsDenied(String),
}

/// Captures display or single-app composited frames.
pub trait ScreenCapturer {
    /// Capture a single JPEG frame for the configured scope.
    fn capture_jpeg(&mut self, scope: CaptureScope, bound: Option<&ProcessRef>) -> Result<Vec<u8>, RuntimeError>;
}

/// Reads sanitized accessibility trees from the bound application.
pub trait ElementInspector {
    /// Return non-secret elements for the bound process.
    fn snapshot(&self, bound: &ProcessRef) -> Result<Vec<UiElement>, RuntimeError>;
}

/// Dispatches approved accessibility or foreground input actions.
pub trait ActionExecutor {
    /// Invoke or click a previously resolved element handle.
    fn tap_element(&mut self, mode: ExecutionMode, element: &UiElement) -> Result<(), RuntimeError>;
    /// Insert single-line or confirmed multi-line text into an element.
    fn fill_element(&mut self, mode: ExecutionMode, element: &UiElement, text: &str) -> Result<(), RuntimeError>;
    /// Release every currently held key or mouse button immediately.
    fn release_all_inputs(&mut self, held: &[String]) -> Result<(), RuntimeError>;
}

/// Verifies process identity and guards against PID reuse.
pub trait ProcessIdentity {
    /// Confirm that `bound` still refers to the exact same running process instance.
    fn verify_alive(&self, bound: &ProcessRef) -> Result<bool, RuntimeError>;
}

/// Monitors global emergency stop (`Esc` twice) and user takeover input.
pub trait InputMonitor {
    /// Poll pending emergency events since last check.
    fn poll_emergency(&mut self) -> Result<Option<String>, RuntimeError>;
}

/// Stores and retrieves API credentials via the OS secure vault.
pub trait SecretStore {
    /// Save a secret under `account_key`.
    fn save(&self, account_key: &str, value: &str) -> Result<(), RuntimeError>;
    /// Read a secret if present.
    fn load(&self, account_key: &str) -> Result<Option<String>, RuntimeError>;
}

/// Manages transparent status badge, highlights, ink drawings, and confirmation pill.
pub trait OverlaySurface {
    /// Clear all active visual annotations immediately.
    fn clear_annotations(&mut self) -> Result<(), RuntimeError>;
}

/// Launches applications, folders, or validated URLs respecting privacy scope.
pub trait AppLauncher {
    /// Open a named application or validated link.
    fn open_target(&mut self, target: &str, scope: CaptureScope) -> Result<(), RuntimeError>;
}

/// Tracks every key or pointer button currently held down by the agent.
#[derive(Debug, Default)]
pub struct HeldInputLedger {
    held: BTreeSet<String>,
}

impl HeldInputLedger {
    /// Record an acquired hold.
    pub fn mark_held(&mut self, name: impl Into<String>) {
        self.held.insert(name.into());
    }

    /// Remove a released hold.
    pub fn mark_released(&mut self, name: &str) {
        self.held.remove(name);
    }

    /// Drain all currently held inputs so the executor can safely release them.
    pub fn drain_all(&mut self) -> Vec<String> {
        let out: Vec<String> = self.held.iter().cloned().collect();
        self.held.clear();
        out
    }
}

/// Enforces runtime-side mode and secure-field guards independently of the engine.
pub fn guard_element_action(mode: ExecutionMode, element: &UiElement) -> Result<(), RuntimeError> {
    if mode == ExecutionMode::Coach {
        return Err(RuntimeError::ModeForbidden("coach mode refuses acting commands".into()));
    }
    if element.is_secure {
        return Err(RuntimeError::SecureFieldBlocked);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_el(secure: bool) -> UiElement {
        UiElement {
            id: 1,
            role: "textfield".into(),
            name: "Search".into(),
            bounds: [10.0, 20.0, 200.0, 32.0],
            enabled: true,
            focused: false,
            is_secure: secure,
        }
    }

    #[test]
    fn coach_mode_blocks_actions() {
        let err = guard_element_action(ExecutionMode::Coach, &sample_el(false));
        assert!(matches!(err, Err(RuntimeError::ModeForbidden(_))));
    }

    #[test]
    fn secure_field_always_blocked() {
        let err = guard_element_action(ExecutionMode::Silent, &sample_el(true));
        assert_eq!(err, Err(RuntimeError::SecureFieldBlocked));
    }

    #[test]
    fn held_input_ledger_drains_cleanly() {
        let mut ledger = HeldInputLedger::default();
        ledger.mark_held("ctrl");
        ledger.mark_held("primary_mouse");
        ledger.mark_released("ctrl");
        assert_eq!(ledger.drain_all(), vec!["primary_mouse"]);
        assert!(ledger.drain_all().is_empty());
    }
}
