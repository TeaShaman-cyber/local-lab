use std::collections::VecDeque;
use theseus_thermal_core::{
    Budget, Event, Observation, ObservationPort, ObservationSession, ObserveError, Offset, Phase,
    Reason, Verdict,
};

struct Port {
    time: u64,
    clock_step: u64,
    statuses: VecDeque<u8>,
    writes: Vec<&'static str>,
    reads: usize,
    fail_data: bool,
    panic_data: bool,
}
impl Port {
    fn new(status: &[u8]) -> Self {
        Self {
            time: 0,
            clock_step: 0,
            statuses: status.iter().copied().collect(),
            writes: vec![],
            reads: 0,
            fail_data: false,
            panic_data: false,
        }
    }
}
impl ObservationPort for Port {
    type Error = &'static str;
    fn now_ns(&mut self) -> u64 {
        self.time += self.clock_step;
        self.time
    }
    fn status(&mut self) -> Result<u8, Self::Error> {
        self.time += 100;
        Ok(self.statuses.pop_front().unwrap_or(0))
    }
    fn begin_read(&mut self) -> Result<(), Self::Error> {
        self.time += 100;
        self.writes.push("read");
        Ok(())
    }
    fn address(&mut self, _: Offset) -> Result<(), Self::Error> {
        self.time += 100;
        self.writes.push("address");
        Ok(())
    }
    fn data(&mut self) -> Result<u8, Self::Error> {
        self.time += 100;
        self.reads += 1;
        assert!(!self.panic_data, "scripted backend panic");
        if self.fail_data {
            Err("io")
        } else {
            Ok(72)
        }
    }
}
fn observe(p: &mut Port, offset: Offset, budget: Budget) -> Observation {
    ObservationSession::new(p).observe(offset, budget).unwrap()
}
fn budget() -> Budget {
    Budget::new(10_000, 8).unwrap()
}

#[test]
fn ordinary_observation_preserves_order_and_evidence() {
    let mut p = Port::new(&[0, 10, 8, 2, 0, 1, 0]);
    let r = observe(&mut p, Offset::Temperature, budget());
    assert_eq!(r.verdict, Verdict::Candidate { raw: 72 });
    assert_eq!(r.offset, Offset::Temperature);
    assert_eq!(r.started_ns, 0);
    assert_eq!(p.writes, ["read", "address"]);
    assert_eq!(p.reads, 1);
    assert_eq!(r.events.last().unwrap().phase, Phase::Post);
}

#[test]
fn busy_initial_mailbox_is_not_drained_or_touched() {
    let mut p = Port::new(&[1]);
    let r = observe(&mut p, Offset::Temperature, budget());
    assert_eq!(r.verdict, Verdict::Unknown(Reason::UnexpectedContext));
    assert!(p.writes.is_empty());
    assert_eq!(p.reads, 0);
}

#[test]
fn timeout_is_bounded_and_never_reads_data() {
    let mut p = Port::new(&[0, 8, 0, 0]);
    let r = observe(&mut p, Offset::Temperature, budget());
    assert_eq!(r.verdict, Verdict::Unknown(Reason::ReadyNotObserved));
    assert_eq!(p.writes, ["read", "address"]);
    assert_eq!(p.reads, 0);
    assert_eq!(
        r.events
            .iter()
            .filter(|e| e.phase == Phase::Response)
            .count(),
        8
    );
}

#[test]
fn foreign_burst_is_rejected_before_data_read() {
    let mut p = Port::new(&[0, 8, 0x19, 0x19, 0x18]);
    let r = observe(&mut p, Offset::TachLow, budget());
    assert_eq!(r.verdict, Verdict::Unknown(Reason::UnexpectedContext));
    assert_eq!(p.reads, 0);
}

#[test]
fn observed_ready_disappearing_never_reads_payload() {
    let mut p = Port::new(&[0, 8, 1, 0, 1]);
    let r = observe(&mut p, Offset::TachLow, budget());
    assert_eq!(r.verdict, Verdict::Unknown(Reason::ReadyDisappeared));
    assert_eq!(p.reads, 0);
}

#[test]
fn deadline_blocks_following_steps() {
    let mut p = Port::new(&[0, 8, 0, 1, 0]);
    let r = observe(&mut p, Offset::Temperature, Budget::new(150, 8).unwrap());
    assert_eq!(r.error, Some(ObserveError::Budget));
    assert_eq!(p.writes, ["read"]);
    assert_eq!(p.reads, 0);
}

#[test]
fn payload_failure_remains_unknown() {
    let mut p = Port::new(&[0, 8, 0, 1]);
    p.fail_data = true;
    let r = observe(&mut p, Offset::Temperature, budget());
    assert_eq!(r.error, Some(ObserveError::Io));
    assert!(matches!(r.verdict, Verdict::Unknown(_)));
    assert_eq!(p.reads, 1);
    assert!(!r
        .events
        .iter()
        .any(|Event { phase, .. }| *phase == Phase::Data));
}

#[test]
fn empty_budget_rejected() {
    assert!(Budget::new(0, 1).is_none());
    assert!(Budget::new(100, 0).is_none());
}

#[test]
fn early_ready_remains_ready_and_is_read_once() {
    let mut p = Port::new(&[0, 8, 1, 1, 0]);
    let r = observe(&mut p, Offset::TachHigh, budget());
    assert_eq!(r.verdict, Verdict::Candidate { raw: 72 });
    assert_eq!(p.reads, 1);
}

#[test]
fn elapsed_time_is_relative_to_nonzero_clock_origin() {
    let mut p = Port::new(&[0, 8, 0, 1, 0]);
    p.time = 1_000_000;
    let r = observe(&mut p, Offset::Temperature, budget());
    assert_eq!(r.started_ns, 1_000_000);
    assert_eq!(r.events[0].at_ns, 100);
    assert_eq!(r.verdict, Verdict::Candidate { raw: 72 });
}

#[test]
fn post_busy_wait_exhausts_budget_instead_of_admitting_payload() {
    let mut p = Port::new(&[0, 8, 0, 1, 2, 2]);
    let r = observe(&mut p, Offset::Temperature, Budget::new(10_000, 2).unwrap());
    assert_eq!(r.error, Some(ObserveError::Budget));
    assert_eq!(r.verdict, Verdict::Unknown(Reason::Handshake));
    assert_eq!(p.reads, 1);
}

#[test]
fn deadline_is_rechecked_before_starting_command() {
    let mut p = Port::new(&[0, 8, 0, 1, 0]);
    p.clock_step = 100;
    let r = observe(&mut p, Offset::Temperature, Budget::new(350, 8).unwrap());
    assert_eq!(r.error, Some(ObserveError::Budget));
    assert!(p.writes.is_empty());
    assert_eq!(p.reads, 0);
}

#[test]
fn multiple_ready_observations_do_not_cancel_evidence_of_disappearance() {
    let mut p = Port::new(&[0, 8, 3, 1, 0, 1, 0]);
    let r = observe(&mut p, Offset::Temperature, budget());
    assert_eq!(r.verdict, Verdict::Unknown(Reason::ReadyDisappeared));
    assert_eq!(p.reads, 0);
}

#[test]
fn session_allows_next_read_after_candidate() {
    let mut p = Port::new(&[0, 8, 0, 1, 0, 0, 8, 0, 1, 0]);
    {
        let mut s = ObservationSession::new(&mut p);
        assert!(matches!(
            s.observe(Offset::Temperature, budget()).unwrap().verdict,
            Verdict::Candidate { .. }
        ));
        assert!(matches!(
            s.observe(Offset::TachLow, budget()).unwrap().verdict,
            Verdict::Candidate { .. }
        ));
    }
    assert_eq!(p.reads, 2);
    assert_eq!(p.writes.len(), 4);
}

#[test]
fn session_quarantines_after_uncertain_transaction_even_if_later_idle() {
    let mut p = Port::new(&[0, 8, 0, 0, 0, 8, 0, 1, 0]);
    {
        let mut s = ObservationSession::new(&mut p);
        let r = s
            .observe(Offset::Temperature, Budget::new(10_000, 1).unwrap())
            .unwrap();
        assert_eq!(r.verdict, Verdict::Unknown(Reason::ReadyNotObserved));
        assert!(s.observe(Offset::TachLow, budget()).is_err());
        assert!(s.observe(Offset::TachHigh, budget()).is_err());
    }
    assert_eq!(p.writes, ["read", "address"]);
    assert_eq!(p.reads, 0);
    assert_eq!(p.statuses.len(), 5);
}

#[test]
fn session_quarantines_on_busy_preamble_without_touching_mailbox() {
    let mut p = Port::new(&[1, 0, 8, 0, 1, 0]);
    {
        let mut s = ObservationSession::new(&mut p);
        assert_eq!(
            s.observe(Offset::FanMode, budget()).unwrap().verdict,
            Verdict::Unknown(Reason::UnexpectedContext)
        );
        assert!(s.observe(Offset::Temperature, budget()).is_err());
    }
    assert!(p.writes.is_empty());
    assert_eq!(p.reads, 0);
    assert_eq!(p.statuses.len(), 5);
}

#[test]
fn session_stays_quarantined_after_backend_panic() {
    let mut p = Port::new(&[0, 8, 0, 1, 0]);
    p.panic_data = true;
    {
        let mut s = ObservationSession::new(&mut p);
        let failed = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let _ = s.observe(Offset::Temperature, budget());
        }));
        assert!(failed.is_err());
        assert!(s.observe(Offset::TachLow, budget()).is_err());
    }
    assert_eq!(p.reads, 1);
    assert_eq!(p.writes, ["read", "address"]);
}
