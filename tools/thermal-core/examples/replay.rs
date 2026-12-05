//! Transient offline replay adapter; not a canonical Warehouse schema.
use std::io::{self, BufRead};
use theseus_thermal_core::{parse_replay, Reason, Verdict};

fn main() -> io::Result<()> {
    for line in io::stdin().lock().lines() {
        println!(
            "{:?}",
            parse_replay(&line?).unwrap_or(Verdict::Unknown(Reason::Malformed))
        );
    }
    Ok(())
}
