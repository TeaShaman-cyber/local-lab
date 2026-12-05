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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn valid_trace_and_unknown_result_are_parsed() {
        assert_eq!(parse("1 pre_ready:0:0 command_ibf_clear:1:8 address_ibf_clear:2:0 obf_wait:3:1 data_read:4:72 post_clear:5:0"), Some(Verdict::Candidate {raw:72}));
        assert_eq!(
            parse("0 pre_ready:0:0 command_ibf_clear:1:8 address_ibf_clear:2:0 obf_wait:3:0"),
            Some(Verdict::Unknown(Reason::ReadyNotObserved))
        );
    }

    #[test]
    fn malformed_projection_is_not_accepted() {
        for line in [
            "",
            "2",
            "1 unknown:0:0",
            "1 pre_ready:-1:0",
            "1 pre_ready:0:256",
            "1 pre_ready:0",
            "1 pre_ready:0:0:1",
        ] {
            assert_eq!(parse(line), None, "{line}");
        }
    }
}
