# Theseus Thermal Core — offline observer (issue #386)

Independent, hardware-neutral Rust core. TPFan is a reference, not a dependency.
The first profile names the four E490 observation offsets (fan mode, temperature,
tachometer low/high). The existing MSR/RAPL/MMIO, ESIF and acoustic collectors
and Warehouse remain independent. A separate Windows adapter prototype lives
under `windows-adapter/`; it reuses the existing signed PawnIO module and is
not yet accepted for live hardware.

## Contract

- `ObservationSession::observe` executes one abstract READ transaction on a caller-supplied
  `ObservationPort` with a whole-operation monotonic time budget and a finite
  poll count per phase. It does not drain, retry, switch layouts, expose fan
  setting writes or consume a response after missing readiness or unexpected
  context.
- The session quarantines itself before starting a transaction and clears that
  state only after a complete candidate. No reset; failures and backend panics
  inhibit subsequent calls within the same session. The caller must hold a
  cooperating-reader lease and must not create a new session on an uncertain
  interface without an independently established recovery boundary. Rust's mutable borrow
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
be the latest release or the final Windows production toolchain. The core
crate has no external dependencies and forbids unsafe code. The separate
Windows adapter pins `sha2` and `windows-sys`; unsafe Win32 calls are confined
to `windows-adapter/src/native.rs`. Dedicated CI runs core and adapter tests
on Linux and Windows. The Windows-only tests exercise OS-local named-mutex
lifecycle only, never PawnIO or EC hardware. Existing Python QA remains in
place.
Rust QA includes LLVM source coverage, RCA cyclomatic complexity and an advisory
line-coverage CRAP proxy, plus cargo-mutants 25.3.1 over src/*.rs. The replay
parser is now a library module with positive and negative tests and is included
in the mutation scope. Coverage scope includes src and examples, not
integration-test files. Stable LLVM 17 does not report branch
coverage here. Reports retain scope and source SHA; no unmeasured functions are
assigned a zero CRAP value. RCA v0.0.25 archive hash pinned from the retrieved
release asset, not an independent publisher checksum. The core mutation shards
use zero-based indices 0..7, with survivors reported as advisory and execution
failures/timeouts rejected. The adapter's portable
profile, lifecycle and wire subset has its own mutation suite; native Win32
code is compiled and exercised by Windows CI, not by Linux mutation runs.
Existing Sonar advisory imports Python coverage only; Rust coverage import and
a cross-language acceptance policy remain pending. Python metrics do not cover
these Rust crates. No live hardware acceptance is inferred from CI.

Local Linux coverage: set RUST_CODE_ANALYSIS to the RCA executable and run
python3 qa/coverage.py /path/to/empty/output (outside the crate), with matching
LLVM_COV and LLVM_PROFDATA (default llvm-cov-17 and llvm-profdata-17).
The CI workflow documents exact tool versions and binary digests.

## Migration

The Windows adapter prototype now pins the exact E490 identity, BIOS and
existing module hash, uses the existing cooperative EC mutex, restricts the
wire API to four named observations, and records per-IOCTL plus lease timing.
The protocol writes only the READ command and address bytes; it has no EC
register-write or fan-setting operation.
It is not yet accepted for live hardware. Next is exact Windows CI review and,
only in a separately scheduled BIOS-authority window with no competing raw
EC owner, a bounded diagnostic comparison against the accepted baseline.
Warehouse should consume typed observations; control/UI remain separate.
No deployment, actuator or TPFan replacement is authorized by this offline crate.
