//! Transient offline replay adapter; one row per line:
//! completed(0/1) followed by phase:relative_ns:byte decimal tokens.
use std::io::{self, BufRead};
use theseus_thermal_core::{classify, Event, Phase, Reason, Verdict};

fn parse(line: &str) -> Option<Verdict> {
    let mut parts = line.split_whitespace();
    let completed = match parts.next()? {
        "0" => false,
        "1" => true,
        _ => return None,
    };
    let events: Option<Vec<Event>> = parts
        .map(|token| {
            let mut fields = token.split(':');
            let phase = match fields.next()? {
                "pre_ready" => Phase::Pre,
                "command_ibf_clear" => Phase::Command,
                "address_ibf_clear" => Phase::Address,
                "obf_wait" => Phase::Response,
                "data_read" => Phase::Data,
                "post_clear" => Phase::Post,
                _ => return None,
            };
            let at_ns = fields.next()?.parse().ok()?;
            let byte = fields.next()?.parse().ok()?;
            if fields.next().is_some() {
                return None;
            }
            Some(Event { phase, at_ns, byte })
        })
        .collect();
    Some(classify(&events?, completed))
}

fn main() -> io::Result<()> {
    for line in io::stdin().lock().lines() {
        println!(
            "{:?}",
            parse(&line?).unwrap_or(Verdict::Unknown(Reason::Malformed))
        );
    }
    Ok(())
}
