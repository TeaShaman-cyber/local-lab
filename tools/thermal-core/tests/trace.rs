use theseus_thermal_core::{classify, Event, Phase, Reason, Verdict};

fn events(samples: &[(Phase, u8)]) -> Vec<Event> {
    samples
        .iter()
        .enumerate()
        .map(|(i, &(phase, byte))| Event {
            phase,
            at_ns: i as u64 * 20_000,
            byte,
        })
        .collect()
}

fn normal() -> Vec<Event> {
    use Phase::*;
    events(&[
        (Pre, 8),
        (Command, 10),
        (Command, 8),
        (Address, 2),
        (Address, 0),
        (Response, 1),
        (Data, 72),
        (Post, 0),
    ])
}

#[test]
fn complete_read_is_only_candidate() {
    assert_eq!(classify(&normal(), true), Verdict::Candidate { raw: 72 });
}

#[test]
fn unexpected_burst_and_command_cannot_be_admitted() {
    use Phase::*;
    let trace = events(&[
        (Pre, 0),
        (Command, 8),
        (Address, 2),
        (Address, 0x19),
        (Response, 0x19),
        (Data, 144),
        (Post, 0x18),
    ]);
    assert_eq!(
        classify(&trace, true),
        Verdict::Unknown(Reason::UnexpectedContext)
    );
}

#[test]
fn absent_ready_is_not_a_read() {
    use Phase::*;
    let trace = events(&[(Pre, 0), (Command, 8), (Address, 0), (Response, 0)]);
    assert_eq!(
        classify(&trace, false),
        Verdict::Unknown(Reason::ReadyNotObserved)
    );
}

#[test]
fn earlier_ready_then_absent_is_distinct() {
    use Phase::*;
    let trace = events(&[(Pre, 0), (Command, 8), (Address, 1), (Response, 0)]);
    assert_eq!(
        classify(&trace, false),
        Verdict::Unknown(Reason::ReadyDisappeared)
    );
}

#[test]
fn early_ready_can_survive_to_response() {
    use Phase::*;
    let trace = events(&[
        (Pre, 0),
        (Command, 8),
        (Address, 1),
        (Response, 1),
        (Data, 55),
        (Post, 0),
    ]);
    assert_eq!(classify(&trace, true), Verdict::Candidate { raw: 55 });
}

#[test]
fn aborted_completed_shape_is_not_admitted() {
    assert_eq!(
        classify(&normal(), false),
        Verdict::Unknown(Reason::Incomplete)
    );
}

#[test]
fn busy_post_read_is_not_admitted() {
    let mut trace = normal();
    trace.last_mut().unwrap().byte = 2;
    assert_eq!(classify(&trace, false), Verdict::Unknown(Reason::Handshake));
}

#[test]
fn skipped_phase_rejected() {
    let mut trace = normal();
    trace.retain(|e| e.phase != Phase::Address);
    assert_eq!(classify(&trace, true), Verdict::Unknown(Reason::Malformed));
}

#[test]
fn backward_time_rejected() {
    let mut trace = normal();
    trace[2].at_ns = 0;
    assert_eq!(classify(&trace, true), Verdict::Unknown(Reason::Malformed));
}

#[test]
fn stale_ready_before_request_rejected() {
    let mut trace = normal();
    trace[0].byte = 1;
    assert_eq!(
        classify(&trace, true),
        Verdict::Unknown(Reason::UnexpectedContext)
    );
}

#[test]
fn repeated_data_rejected() {
    let mut trace = normal();
    trace.insert(7, trace[6]);
    assert_eq!(classify(&trace, true), Verdict::Unknown(Reason::Malformed));
}

#[test]
fn asynchronous_event_flags_are_not_command_or_burst() {
    let mut trace = normal();
    trace[5].byte = 0x61;
    trace[7].byte = 0x20;
    assert_eq!(classify(&trace, true), Verdict::Candidate { raw: 72 });
}

#[test]
fn response_with_input_busy_is_not_admitted() {
    let mut trace = normal();
    trace[5].byte = 3;
    assert_eq!(classify(&trace, true), Verdict::Unknown(Reason::Handshake));
}

#[test]
fn empty_or_truncated_capture_is_unknown() {
    assert_eq!(classify(&[], true), Verdict::Unknown(Reason::Incomplete));
    let trace = normal();
    assert_eq!(
        classify(&trace[..7], true),
        Verdict::Unknown(Reason::Incomplete)
    );
}

#[test]
fn new_input_during_response_cannot_be_hidden_by_later_idle() {
    use Phase::*;
    let trace = events(&[
        (Pre, 0),
        (Command, 8),
        (Address, 0),
        (Response, 2),
        (Response, 1),
        (Data, 72),
        (Post, 0),
    ]);
    assert_eq!(classify(&trace, true), Verdict::Unknown(Reason::Handshake));
}

#[test]
fn initially_busy_mailbox_cannot_be_hidden_by_later_idle() {
    use Phase::*;
    let trace = events(&[
        (Pre, 2),
        (Pre, 0),
        (Command, 8),
        (Address, 0),
        (Response, 1),
        (Data, 72),
        (Post, 0),
    ]);
    assert_eq!(classify(&trace, true), Verdict::Unknown(Reason::Handshake));
}

#[test]
fn command_flag_without_burst_is_still_unexpected() {
    let mut trace = normal();
    trace[5].byte = 9;
    assert_eq!(
        classify(&trace, true),
        Verdict::Unknown(Reason::UnexpectedContext)
    );
}

#[test]
fn command_or_address_incomplete_handshake_rejected() {
    for index in [2, 4] {
        let mut trace = normal();
        trace[index].byte |= 2;
        assert_eq!(classify(&trace, true), Verdict::Unknown(Reason::Handshake));
    }
}

#[test]
fn equal_timestamp_is_allowed_by_clock_contract() {
    let mut trace = normal();
    trace[1].at_ns = trace[0].at_ns;
    assert_eq!(classify(&trace, true), Verdict::Candidate { raw: 72 });
}

#[test]
fn ready_persists_through_multiple_samples_before_disappearance() {
    use Phase::*;
    let trace = events(&[
        (Pre, 0),
        (Command, 8),
        (Address, 1),
        (Response, 1),
        (Response, 0),
        (Response, 1),
        (Data, 72),
        (Post, 0),
    ]);
    assert_eq!(
        classify(&trace, true),
        Verdict::Unknown(Reason::ReadyDisappeared)
    );
}
