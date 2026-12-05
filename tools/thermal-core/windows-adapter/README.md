# Theseus Thermal Windows Adapter (issue #386)

This is a separate Windows-only boundary around the hardware-neutral
`theseus-thermal-core`. It uses the already-installed, previously verified
PawnIO driver and one exact E490 `LpcACPIEC.bin` module. It does not install or
replace a driver, alter firmware, write fan settings, or replace TPFan.

## Exact machine and module profile

- Manufacturer: `LENOVO`
- Product: `20N8000SRT`
- Family: `ThinkPad E490`
- BIOS: `R0YET55W (1.38 )`
- Module size: 2612 bytes
- Module SHA-256: `c38fd116e7aff4d1fdb0a494e296be0a6708e5a22fc72f14587442fb7f8f7906`

Preparation reads the Windows BIOS registry identity and hashes at most
2613 bytes from the supplied module path. It does not open PawnIO. The
`e490-profile-check` example runs this preflight with the default E490 module
path (or one supplied as an argument) and explicitly reports that it did not
open PawnIO or access the EC.

## Observation lifecycle

- Each observation takes the existing `Global\\Access_EC` cooperating mutex
  non-blockingly, opens the existing PawnIO device, loads the exact verified
  module and performs one bounded read through the core. The IOCTL device type
  and function numbers match PawnIO's public `PawnIO/include/pawnio_um.h`
  definitions (41394, 0x821 and 0x841; METHOD_BUFFERED / FILE_ANY_ACCESS).
- The mutex is released after that one observation, including on error. It is
  not held while the observer is idle, so it does not monopolize the baseline
  reader.
- Busy means no lease was obtained and is retryable. Abandoned mutex, module
  load failure, transport/protocol uncertainty, incomplete observation or
  failed mutex release permanently quarantine that prepared observer instance.
  There is no reset method. A new prepared instance after uncertainty requires
  an independently established recovery boundary; constructing one is not
  itself evidence of recovery.
- Successful candidates may be observed repeatedly using the same prepared
  instance. Each is a separate transaction and retains per-IOCTL monotonic
  start/end spans plus total mutex hold time.
- The mutex is cooperative only. It does not establish ownership relative to
  ACPI.sys, firmware, SMI/SCI, or non-cooperating readers.
- Synchronous `DeviceIoControl` cannot be cancelled by the core's logical
  deadline. The recorded duration exposes an overrun after return; it is not
  a hard upper bound on a stuck kernel call.
- The adapter exposes only the four named E490 observation offsets. There is
  no arbitrary I/O API, EC register-write operation or fan-setting command.
  The command/address bytes written to the I/O ports are only the existing
  protocol steps required to perform an EC READ.

## Evidence and acceptance boundary

The fixed offsets follow the E490-specific firmware and strict-read evidence
recorded in local-lab issues #348 and #386: `0x2f` fan mode, `0x78` THM0
temperature input, and `0x84/0x85` tachometer pair. They remain observations,
not qualified physical temperature/RPM or actuator input.

Linux tests cover portable profile, module-hash, wire encoding and lifecycle
logic. Windows CI additionally compiles the native Win32 boundary and tests
the local named-mutex lifecycle. Neither CI nor these tests prove real EC
ownership, response identity, physical sensor calibration or hardware
acceptance.

No live EC transaction is part of build/test CI. Any future E490 diagnostic
must use a bounded, explicitly scheduled BIOS-authority window, must not
compete with an independent raw EC owner, and must preserve TPFan and
Warehouse rollback paths. E490 remains under BIOS fan authority; L14 is
unchanged.

## QA

From this directory:

```sh
cargo test --locked --all-targets
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
```

The pinned root workflow runs the portable and Windows-specific tests on
Ubuntu and Windows with Rust 1.75.0. The Windows job also publishes the
read-only profile checker as a short-retention artifact for direct E490
preflight; this is not a hardware transaction.
