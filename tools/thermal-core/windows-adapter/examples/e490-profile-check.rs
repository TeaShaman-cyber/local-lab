//! Read-only Windows E490 identity/module preflight. Does not open PawnIO or access EC.
#[cfg(windows)]
fn main() {
    use std::path::PathBuf;

    if std::env::args_os().nth(1).as_deref() == Some(std::ffi::OsStr::new("--clock-only")) {
        match theseus_thermal_windows::clock_preflight() {
            Ok(anchor) => println!("{anchor}; PawnIO_NOT_OPENED; EC_NOT_ACCESSED"),
            Err(error) => {
                eprintln!("clock_error={error}");
                std::process::exit(2);
            }
        }
        return;
    }
    let module = std::env::args_os()
        .nth(1)
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(r"C:\Theseus\E490\TPFan\LpcACPIEC.bin"));

    match theseus_thermal_windows::prepare(&module) {
        Ok(_) => println!("E490_PROFILE_AND_MODULE_OK; PawnIO_NOT_OPENED; EC_NOT_ACCESSED"),
        Err(error) => {
            eprintln!("E490_PROFILE_CHECK_FAILED: {error:?}");
            std::process::exit(2);
        }
    }
}

#[cfg(not(windows))]
fn main() {
    println!("WINDOWS_ONLY; PawnIO_NOT_OPENED; EC_NOT_ACCESSED");
}
