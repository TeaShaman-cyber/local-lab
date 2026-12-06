//! Versioned diagnostic receipt. No physical qualification or actuation.
use crate::CallSpan;
use std::fmt::Write;
use theseus_thermal_core::{Observation, Verdict};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mode {
    Help,
    ObserveOnce,
}

pub fn parse_mode(args: &[&str]) -> Option<Mode> {
    match args {
        ["--help"] => Some(Mode::Help),
        ["--observe-once"] => Some(Mode::ObserveOnce),
        _ => None,
    }
}

pub fn report(
    observation: &Observation,
    module_load: CallSpan,
    spans: &[CallSpan],
    lease_hold_ns: u64,
    lease_release_ok: bool,
) -> (String, i32) {
    let mut text = String::new();
    let candidate = matches!(observation.verdict, Verdict::Candidate { .. })
        && observation.error.is_none()
        && lease_release_ok
        && module_load.outcome.is_ok()
        && spans.iter().all(|span| span.outcome.is_ok());
    writeln!(text, "schema=theseus.ec-observation.v1").unwrap();
    writeln!(text, "offset={:?}", observation.offset).unwrap();
    writeln!(text, "started_ns={}", observation.started_ns).unwrap();
    writeln!(text, "verdict={:?}", observation.verdict).unwrap();
    writeln!(text, "error={:?}", observation.error).unwrap();
    writeln!(text, "transport_candidate={candidate}").unwrap();
    writeln!(text, "physical_measurement_qualified=false").unwrap();
    writeln!(text, "lease_hold_ns={lease_hold_ns}").unwrap();
    writeln!(text, "lease_release_ok={lease_release_ok}").unwrap();
    for e in &observation.events {
        writeln!(
            text,
            "event phase={:?} at_ns={} byte={}",
            e.phase, e.at_ns, e.byte
        )
        .unwrap();
    }
    for span in std::iter::once(&module_load).chain(spans) {
        writeln!(
            text,
            "call operation={:?} start_ns={} end_ns={} outcome={:?}",
            span.operation, span.start_ns, span.end_ns, span.outcome
        )
        .unwrap();
    }
    (text, if candidate { 0 } else { 3 })
}
