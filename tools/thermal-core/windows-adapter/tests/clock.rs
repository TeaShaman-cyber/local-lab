use theseus_thermal_windows::ClockAnchor;

#[test]
fn anchor_preserves_tick_interval_and_frequency() {
    let a = ClockAnchor::new(123, 456, 10_000_000, 1000, 1003).unwrap();
    assert_eq!(a.to_string(), "clock=qpc pid=123 tid=456 frequency_hz=10000000 origin_before_ticks=1000 origin_after_ticks=1003");
}
#[test]
fn invalid_clock_identity_rejected() {
    for fields in [
        (0, 1, 1, 0, 1),
        (1, 0, 1, 0, 1),
        (1, 1, 0, 0, 1),
        (1, 1, -1, 0, 1),
        (1, 1, 1, -1, 1),
        (1, 1, 1, 2, 1),
    ] {
        assert!(ClockAnchor::new(fields.0, fields.1, fields.2, fields.3, fields.4).is_none());
    }
}
#[test]
fn equal_ticks_are_allowed() {
    assert!(ClockAnchor::new(1, 1, 10_000_000, 10, 10).is_some());
}
