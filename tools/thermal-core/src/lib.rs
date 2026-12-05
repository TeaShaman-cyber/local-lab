#![forbid(unsafe_code)]

//! Offline admission of EC read observations, independent of TPFan.
//! A candidate is not an authenticated response or a control-grade measurement.

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u8)]
pub enum Phase {
    Pre,
    Command,
    Address,
    Response,
    Data,
    Post,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Event {
    pub phase: Phase,
    /// Monotonic time relative to this acquisition, in nanoseconds.
    pub at_ns: u64,
    /// Observed status byte, or payload in Phase::Data.
    pub byte: u8,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Reason {
    Malformed,
    Incomplete,
    Handshake,
    UnexpectedContext,
    ReadyNotObserved,
    ReadyDisappeared,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Verdict {
    Candidate { raw: u8 },
    Unknown(Reason),
}

const OBF: u8 = 1;
const IBF: u8 = 2;
const CMD: u8 = 8;
const BURST: u8 = 16;

fn phase_end(event: Event) -> Result<(), Reason> {
    let status = event.byte;
    match event.phase {
        Phase::Pre | Phase::Post if status & (IBF | OBF) != 0 => Err(Reason::Handshake),
        Phase::Command | Phase::Address if status & IBF != 0 => Err(Reason::Handshake),
        Phase::Response if status & OBF == 0 => Err(Reason::ReadyNotObserved),
        Phase::Response if status & IBF != 0 => Err(Reason::Handshake),
        _ => Ok(()),
    }
}

fn unexpected_context(event: Event) -> bool {
    use Phase::*;
    let status = event.byte;
    event.phase != Data
        && (status & BURST != 0
            || (matches!(event.phase, Address | Response | Post) && status & CMD != 0)
            || (matches!(event.phase, Pre | Command) && status & OBF != 0))
}

fn context_error(event: Event) -> Option<Reason> {
    if unexpected_context(event) {
        Some(Reason::UnexpectedContext)
    } else if matches!(event.phase, Phase::Pre | Phase::Response) && event.byte & IBF != 0 {
        Some(Reason::Handshake)
    } else {
        None
    }
}

/// Assess the observed trace, not unseen hardware events. The caller must pass
/// a single transaction, including its terminal outcome. Compressed traces
/// cannot prove the absence of changes between observations.
/// No ownership or freshness guarantee is inferred, even for Candidate.
pub fn classify(events: &[Event], completed: bool) -> Verdict {
    match inspect(events, completed) {
        Ok(raw) => Verdict::Candidate { raw },
        Err(reason) => Verdict::Unknown(reason),
    }
}

fn inspect(events: &[Event], completed: bool) -> Result<u8, Reason> {
    let first = events.first().ok_or(Reason::Incomplete)?;
    if first.phase != Phase::Pre {
        return Err(Reason::Malformed);
    }
    let mut previous: Option<Event> = None;
    let mut ready_seen = false;
    let mut raw = None;
    for &event in events {
        if let Some(prev) = previous {
            let step = event.phase as u8;
            let prior = prev.phase as u8;
            if event.at_ns < prev.at_ns || step < prior || step > prior + 1 {
                return Err(Reason::Malformed);
            }
            if event.phase != prev.phase {
                phase_end(prev)?;
            }
        }
        if let Some(reason) = context_error(event) {
            return Err(reason);
        }
        if matches!(event.phase, Phase::Address | Phase::Response) {
            if ready_seen && event.byte & OBF == 0 {
                return Err(Reason::ReadyDisappeared);
            }
            ready_seen |= event.byte & OBF != 0;
        }
        if event.phase == Phase::Data && raw.replace(event.byte).is_some() {
            return Err(Reason::Malformed);
        }
        previous = Some(event);
    }
    let last = previous.ok_or(Reason::Incomplete)?;
    phase_end(last)?;
    if !completed || last.phase != Phase::Post {
        return Err(Reason::Incomplete);
    }
    raw.ok_or(Reason::Incomplete)
}

mod observe;
pub use observe::{
    Budget, Observation, ObservationPort, ObservationSession, ObserveError, Offset, Quarantined,
};

mod replay;
pub use replay::parse_replay;
