//! Single diagnostic observation, not a service or controller.
use theseus_thermal_windows::diagnostic::{parse_mode, Mode};

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let refs: Vec<&str> = args.iter().map(String::as_str).collect();
    match parse_mode(&refs) {
        Some(Mode::Help) => println!(
            "e490-observe --observe-once (one fan-mode observation; no retries or fan setting)"
        ),
        Some(Mode::ObserveOnce) => std::process::exit(observe_once()),
        None => {
            eprintln!("Expected --help or --observe-once");
            std::process::exit(2);
        }
    }
}

#[cfg(windows)]
fn observe_once() -> i32 {
    use std::path::Path;
    use theseus_thermal_core::{Budget, Offset};
    use theseus_thermal_windows::{diagnostic::report, prepare};
    let mut observer = match prepare(Path::new(r"C:\Theseus\E490\TPFan\LpcACPIEC.bin")) {
        Ok(observer) => observer,
        Err(error) => {
            eprintln!("preflight_error={error:?}");
            return 2;
        }
    };
    // Experimental logical bound, not an OS-enforced driver-call timeout.
    let budget = Budget::new(2_000_000, 32).expect("positive constant budget");
    match observer.observe_once(Offset::FanMode, budget) {
        Ok(receipt) => {
            let (text, code) = report(
                &receipt.observation,
                receipt.module_load,
                &receipt.spans,
                receipt.lease_hold_ns,
                receipt.lease_release.is_ok(),
            );
            print!("{text}");
            println!("{}", receipt.clock_anchor);
            code
        }
        Err(error) => {
            eprintln!("adapter_error={error:?}");
            3
        }
    }
}

#[cfg(not(windows))]
fn observe_once() -> i32 {
    eprintln!("WINDOWS_ONLY; no hardware access");
    2
}
