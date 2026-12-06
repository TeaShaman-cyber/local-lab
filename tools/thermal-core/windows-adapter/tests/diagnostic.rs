use theseus_thermal_core::{Event, Observation, ObserveError, Offset, Phase, Reason, Verdict};
use theseus_thermal_windows::diagnostic::{parse_mode, report, Mode};
use theseus_thermal_windows::{CallSpan, IoFailure, Operation};

fn obs(verdict: Verdict, error: Option<ObserveError>) -> Observation {
    Observation {
        offset: Offset::FanMode,
        started_ns: 100,
        events: vec![Event {
            phase: Phase::Pre,
            at_ns: 10,
            byte: 0,
        }],
        verdict,
        error,
    }
}
fn span() -> CallSpan {
    CallSpan {
        operation: Operation::ModuleLoad,
        start_ns: 0,
        end_ns: 90,
        outcome: Ok(()),
    }
}
#[test]
fn explicit_single_read_only() {
    assert_eq!(parse_mode(&["--observe-once"]), Some(Mode::ObserveOnce));
    assert_eq!(parse_mode(&["--help"]), Some(Mode::Help));
    for args in [
        vec![],
        vec!["--observe-once", "--observe-once"],
        vec!["--write"],
        vec!["--observe-once", "0x84"],
    ] {
        assert_eq!(parse_mode(&args), None);
    }
}
#[test]
fn candidate_and_release_required() {
    let o = obs(Verdict::Candidate { raw: 128 }, None);
    let (s, code) = report(&o, span(), &[], 200, true);
    assert_eq!(code, 0);
    assert!(s.contains("verdict=Candidate { raw: 128 }"));
    assert!(s.contains("physical_measurement_qualified=false"));
    assert!(s.contains("lease_release_ok=true"));
    let (s, code) = report(&o, span(), &[], 200, false);
    assert_eq!(code, 3);
    assert!(s.contains("lease_release_ok=false"));
}
#[test]
fn unknown_reports_phase_and_error() {
    let o = obs(
        Verdict::Unknown(Reason::ReadyNotObserved),
        Some(ObserveError::Budget),
    );
    let (s, code) = report(
        &o,
        span(),
        &[CallSpan {
            operation: Operation::Status,
            start_ns: 100,
            end_ns: 110,
            outcome: Err(IoFailure::Os(5)),
        }],
        200,
        true,
    );
    assert_eq!(code, 3);
    for token in [
        "schema=theseus.ec-observation.v1",
        "ReadyNotObserved",
        "Budget",
        "phase=Pre",
        "at_ns=10",
        "operation=Status",
        "Os(5)",
    ] {
        assert!(s.contains(token), "{token}");
    }
}

#[test]
fn errors_cannot_be_hidden_by_candidate_verdict() {
    let candidate = Verdict::Candidate { raw: 128 };
    let o = obs(candidate, Some(ObserveError::Io));
    assert_eq!(report(&o, span(), &[], 200, true).1, 3);
    let o = obs(candidate, None);
    let bad = CallSpan {
        outcome: Err(IoFailure::Os(5)),
        ..span()
    };
    assert_eq!(report(&o, bad, &[], 200, true).1, 3);
    assert_eq!(report(&o, span(), &[bad], 200, true).1, 3);
}
