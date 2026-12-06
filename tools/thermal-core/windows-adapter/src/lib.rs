#![deny(unsafe_op_in_unsafe_fn)]

//! Windows observation boundary, separate from the platform-neutral core.
//! No driver installer, fan setting API, or arbitrary port/register API.

use sha2::{Digest, Sha256};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Identity<'a> {
    pub manufacturer: &'a str,
    pub product: &'a str,
    pub family: &'a str,
    pub bios: &'a str,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ProfileError {
    Machine,
    Module,
}

pub fn verify_profile(identity: Identity<'_>) -> Result<(), ProfileError> {
    if identity
        != (Identity {
            manufacturer: "LENOVO",
            product: "20N8000SRT",
            family: "ThinkPad E490",
            bios: "R0YET55W (1.38 )",
        })
    {
        return Err(ProfileError::Machine);
    }
    Ok(())
}

// Exact existing signed module used in the E490 diagnostic receipt.
pub const MODULE_LEN: usize = 2612;
const MODULE_SHA: [u8; 32] = [
    0xc3, 0x8f, 0xd1, 0x16, 0xe7, 0xaf, 0xf4, 0xd1, 0xfd, 0xb0, 0xa4, 0x94, 0xe2, 0x96, 0xbe, 0x0a,
    0x67, 0x08, 0xe5, 0xa2, 0x2f, 0xc7, 0x2f, 0x14, 0x58, 0x74, 0x42, 0xfb, 0x7f, 0x8f, 0x79, 0x06,
];

fn matches_pin(bytes: &[u8], expected_len: usize, expected_sha: [u8; 32]) -> bool {
    bytes.len() == expected_len && Sha256::digest(bytes)[..] == expected_sha
}

pub fn verify_module(bytes: &[u8]) -> Result<(), ProfileError> {
    if !matches_pin(bytes, MODULE_LEN, MODULE_SHA) {
        return Err(ProfileError::Module);
    }
    Ok(())
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LeaseOutcome {
    Acquired,
    Abandoned,
    Busy,
    Failed,
}

/// Windows WAIT_EVENT values. Abandoned grants ownership but is not a clean lease.
pub fn lease_outcome(wait: u32) -> LeaseOutcome {
    match wait {
        0 => LeaseOutcome::Acquired,
        128 => LeaseOutcome::Abandoned,
        258 => LeaseOutcome::Busy,
        _ => LeaseOutcome::Failed,
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Operation {
    ModuleLoad,
    Status,
    BeginRead,
    Address,
    Data,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum IoFailure {
    Os(i32),
    ReplySize { expected: u32, actual: u32 },
    ReplyValue,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CallSpan {
    pub operation: Operation,
    pub start_ns: u64,
    pub end_ns: u64,
    pub outcome: Result<(), IoFailure>,
}

#[cfg(any(windows, test))]
#[derive(Debug, Default)]
struct SessionState {
    quarantined: bool,
}

#[cfg(any(windows, test))]
impl SessionState {
    fn new() -> Self {
        Self::default()
    }

    /// Quarantine before any OS or driver call; an unwind therefore fails closed.
    fn begin(&mut self) -> bool {
        if self.quarantined {
            return false;
        }
        self.quarantined = true;
        true
    }

    /// Only a known-clean outcome clears quarantine. Busy preflight has no EC I/O;
    /// candidates require both protocol admission and successful lease release.
    fn finish(&mut self, known_clean: bool) {
        if known_clean {
            self.quarantined = false;
        }
    }
}

#[cfg(any(windows, test))]
mod wire;

#[cfg(windows)]
mod native;
#[cfg(windows)]
pub use native::{clock_preflight, prepare, AdapterError, PreparedObserver, Receipt};

#[cfg(test)]
mod lifecycle_tests {
    use super::{matches_pin, SessionState};
    use sha2::{Digest, Sha256};

    #[test]
    fn pinned_blob_requires_both_exact_length_and_digest() {
        let sample = b"known test module fixture";
        let digest: [u8; 32] = Sha256::digest(sample).into();
        assert!(matches_pin(sample, sample.len(), digest));
        assert!(!matches_pin(sample, sample.len() + 1, digest));
        assert!(!matches_pin(b"different fixture", sample.len(), digest));
    }

    #[test]
    fn successful_observations_keep_session_available() {
        let mut state = SessionState::new();
        assert!(state.begin());
        state.finish(true);
        assert!(state.begin());
        state.finish(true);
        assert!(state.begin());
    }

    #[test]
    fn uncertain_observation_quarantines_all_later_calls() {
        let mut state = SessionState::new();
        assert!(state.begin());
        state.finish(false);
        assert!(!state.begin());
    }

    #[test]
    fn an_unwound_in_flight_observation_remains_quarantined() {
        let mut state = SessionState::new();
        assert!(state.begin());
        // No completion: models panic or process interruption during I/O.
        assert!(!state.begin());
    }
}

pub mod diagnostic;

mod clock;
pub use clock::ClockAnchor;
