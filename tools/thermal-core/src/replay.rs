use crate::{classify, Event, Phase, Verdict};

fn phase(value: &str) -> Option<Phase> {
    match value {
        "pre_ready" => Some(Phase::Pre),
        "command_ibf_clear" => Some(Phase::Command),
        "address_ibf_clear" => Some(Phase::Address),
        "obf_wait" => Some(Phase::Response),
        "data_read" => Some(Phase::Data),
        "post_clear" => Some(Phase::Post),
        _ => None,
    }
}

fn event(token: &str) -> Option<Event> {
    let mut fields = token.split(':');
    let phase = phase(fields.next()?)?;
    let at_ns = fields.next()?.parse().ok()?;
    let byte = fields.next()?.parse().ok()?;
    if fields.next().is_some() {
        return None;
    }
    Some(Event { phase, at_ns, byte })
}

/// Parse one transient trace projection, preserving the existing CLI format.
pub fn parse_replay(line: &str) -> Option<Verdict> {
    let mut parts = line.split_whitespace();
    let completed = match parts.next()? {
        "0" => false,
        "1" => true,
        _ => return None,
    };
    let events: Option<Vec<Event>> = parts.map(event).collect();
    Some(classify(&events?, completed))
}
