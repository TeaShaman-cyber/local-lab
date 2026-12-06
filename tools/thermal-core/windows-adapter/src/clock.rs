//! Correlation metadata; the origin is an interval, not an exact point.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ClockAnchor {
    pid: u32,
    tid: u32,
    frequency: i64,
    before: i64,
    after: i64,
}

impl ClockAnchor {
    pub fn new(pid: u32, tid: u32, frequency: i64, before: i64, after: i64) -> Option<Self> {
        if pid == 0 || tid == 0 || frequency <= 0 || before < 0 || after < before {
            return None;
        }
        Some(Self {
            pid,
            tid,
            frequency,
            before,
            after,
        })
    }
}

impl std::fmt::Display for ClockAnchor {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(
            f,
            "clock=qpc pid={} tid={} frequency_hz={} origin_before_ticks={} origin_after_ticks={}",
            self.pid, self.tid, self.frequency, self.before, self.after
        )
    }
}
