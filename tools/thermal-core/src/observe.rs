use crate::{classify, context_error, Event, Phase, Verdict, IBF, OBF};

/// The E490 diagnostic observation profile. No arbitrary offsets or actuator API.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Offset {
    FanMode,
    Temperature,
    TachLow,
    TachHigh,
}

/// The caller owns the cooperating-reader lease for the entire operation.
/// A mutable borrow prevents concurrent use of this object, not OS-level access.
/// Methods must themselves return in bounded time; the core cannot cancel a blocked IOCTL.
pub trait ObservationPort {
    type Error;
    fn now_ns(&mut self) -> u64;
    fn status(&mut self) -> Result<u8, Self::Error>;
    fn begin_read(&mut self) -> Result<(), Self::Error>;
    fn address(&mut self, offset: Offset) -> Result<(), Self::Error>;
    fn data(&mut self) -> Result<u8, Self::Error>;
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Budget {
    duration_ns: u64,
    polls_per_phase: u32,
}

impl Budget {
    /// Caller-selected experimental bounds, not validated hardware timing limits.
    pub fn new(duration_ns: u64, polls_per_phase: u32) -> Option<Self> {
        if duration_ns == 0 || polls_per_phase == 0 {
            return None;
        }
        Some(Self {
            duration_ns,
            polls_per_phase,
        })
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ObserveError {
    Budget,
    Io,
    Clock,
    Protocol,
}

#[derive(Debug)]
pub struct Observation {
    pub offset: Offset,
    pub started_ns: u64,
    pub events: Vec<Event>,
    pub verdict: Verdict,
    pub error: Option<ObserveError>,
}

struct Reader<'a, P> {
    port: &'a mut P,
    budget: Budget,
    start: u64,
    last: u64,
    events: Vec<Event>,
    ready_seen: bool,
}

impl<P: ObservationPort> Reader<'_, P> {
    fn elapsed(&mut self) -> Result<u64, ObserveError> {
        let now = self.port.now_ns();
        if now < self.last {
            return Err(ObserveError::Clock);
        }
        self.last = now;
        Ok(now - self.start)
    }

    fn within_budget(&self, elapsed: u64) -> Result<(), ObserveError> {
        if elapsed >= self.budget.duration_ns {
            return Err(ObserveError::Budget);
        }
        Ok(())
    }

    fn check_time(&mut self) -> Result<(), ObserveError> {
        let elapsed = self.elapsed()?;
        self.within_budget(elapsed)
    }

    fn record(&mut self, phase: Phase, byte: u8) -> Result<(), ObserveError> {
        let at_ns = self.elapsed()?;
        let event = Event { phase, at_ns, byte };
        self.events.push(event);
        self.within_budget(at_ns)?;
        if context_error(event).is_some() {
            return Err(ObserveError::Protocol);
        }
        if matches!(phase, Phase::Address | Phase::Response) {
            if self.ready_seen && byte & OBF == 0 {
                return Err(ObserveError::Protocol);
            }
            self.ready_seen |= byte & OBF != 0;
        }
        Ok(())
    }

    fn status(&mut self, phase: Phase) -> Result<u8, ObserveError> {
        self.check_time()?;
        let byte = self.port.status().map_err(|_| ObserveError::Io)?;
        self.record(phase, byte)?;
        Ok(byte)
    }

    fn wait(&mut self, phase: Phase, mask: u8, expected: u8) -> Result<(), ObserveError> {
        for _ in 0..self.budget.polls_per_phase {
            if self.status(phase)? & mask == expected {
                return Ok(());
            }
        }
        Err(ObserveError::Budget)
    }

    fn run(&mut self, offset: Offset) -> Result<(), ObserveError> {
        // Do not consume stale data or wait out an already occupied mailbox.
        if self.status(Phase::Pre)? & (IBF | OBF) != 0 {
            return Err(ObserveError::Protocol);
        }
        self.check_time()?;
        self.port.begin_read().map_err(|_| ObserveError::Io)?;
        self.wait(Phase::Command, IBF, 0)?;
        self.check_time()?;
        self.port.address(offset).map_err(|_| ObserveError::Io)?;
        self.wait(Phase::Address, IBF, 0)?;
        self.wait(Phase::Response, IBF | OBF, OBF)?;
        self.check_time()?;
        let value = self.port.data().map_err(|_| ObserveError::Io)?;
        self.record(Phase::Data, value)?;
        self.wait(Phase::Post, IBF | OBF, 0)
    }
}

/// Execute one observation with no drain, retry, or actuator operations.
/// The supplied port is currently only exercised with scripted test doubles.
/// A failure does not establish that the interface is idle or safe to reuse.
fn observe<P: ObservationPort>(port: &mut P, offset: Offset, budget: Budget) -> Observation {
    let start = port.now_ns();
    let mut reader = Reader {
        port,
        budget,
        start,
        last: start,
        events: Vec::new(),
        ready_seen: false,
    };
    let error = reader.run(offset).err();
    let verdict = classify(&reader.events, error.is_none());
    Observation {
        offset,
        started_ns: start,
        events: reader.events,
        verdict,
        error,
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Quarantined;

/// A cooperating-reader session. The caller must hold its external lease
/// throughout this object's lifetime and must not create a fresh session
/// after uncertainty without an independently established recovery boundary.
pub struct ObservationSession<'a, P> {
    port: &'a mut P,
    quarantined: bool,
}

impl<'a, P: ObservationPort> ObservationSession<'a, P> {
    pub fn new(port: &'a mut P) -> Self {
        Self {
            port,
            quarantined: false,
        }
    }

    /// No reset or retry. Quarantine is set before any backend call, including
    /// a call that panics, and cleared only for a complete candidate.
    pub fn observe(&mut self, offset: Offset, budget: Budget) -> Result<Observation, Quarantined> {
        if self.quarantined {
            return Err(Quarantined);
        }
        self.quarantined = true;
        let result = observe(self.port, offset, budget);
        if result.error.is_none() && matches!(result.verdict, Verdict::Candidate { .. }) {
            self.quarantined = false;
        }
        Ok(result)
    }
}
