# Theseus Thermal Core — offline observer (issue #386)

Independent, hardware-neutral Rust core. TPFan is a reference, not a dependency.
The first profile names the four E490 observation offsets (fan mode, temperature,
tachometer low/high). The existing MSR/RAPL/MMIO, ESIF and acoustic collectors
and Warehouse remain independent. No new driver or live port adapter is included.

## Contract

- `observe` executes one abstract READ transaction on a caller-supplied
  `ObservationPort` with a whole-operation monotonic time budget and a finite
  poll count per phase. It does not drain, retry, switch layouts, expose fan
  setting writes or consume a response after missing readiness or unexpected
  context.
- The caller must hold a cooperating-reader lease and must not reuse an
  uncertain interface automatically after failure. Rust's mutable borrow
  is not ownership of the OS EC. The core cannot cancel a blocking backend call.
- `classify` also admits recorded, phase-ordered traces. An unexpected CMD/BURST
  context, stale or missing OBF, disappearance of observed readiness, invalid
  phase transition, backward time, failed handshake or incomplete outcome
  produces Unknown. Event records are relative monotonic observation
  completion times, not hardware assertion times. Raw observations are retained.
- Candidate is deliberately NOT a qualified physical measurement, not a proof
  of response identity, freshness or exclusive EC ownership, and not an
  actuator input. Async SCI/SMI flags alone do not prove a competing actor.
- The offline replay example consumes a transient text projection of existing
  phase trace JSON (completed 0/1, then phase:relative_ns:byte tokens). This is
  not a new canonical Warehouse schema. Legacy compressed traces cannot show
  unobserved transitions between samples.

## QA

```sh
cd tools/thermal-core
cargo test --locked --offline --all-targets
cargo fmt --check
cargo clippy --locked --offline --all-targets -- -D warnings
```

Rust 1.75.0 is the initial tested toolchain and minimum supported version,
selected from the existing Ubuntu package repository. It is not claimed to
be the latest release or the final Windows production toolchain. No crates
beyond the standard library; unsafe code forbidden. Dedicated CI runs the
same checks on Linux and Windows. Existing Python QA remains in place.
Rust coverage, mutation testing, CRAP and Sonar analysis are not yet established;
Python metrics do not cover this crate. No hardware or Windows adapter
acceptance is inferred from these tests.

## Migration

Next: a separately reviewed Windows adapter with explicit device identity,
existing signed driver, cooperating ownership and complete I/O timing evidence;
bounded diagnostic comparison with the accepted baseline, no concurrent
independent raw owner, BIOS authority and existing protections preserved.
Warehouse should consume typed observations; control/UI remain separate.
No deployment, actuator or TPFan replacement is authorized by this offline crate.
