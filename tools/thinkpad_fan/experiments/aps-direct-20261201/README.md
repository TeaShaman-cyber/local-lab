# R17 APS direct control — historical experiment (2026-12-01)

Research record for [#289](https://github.com/TeaShaman-cyber/local-lab/issues/289),
not a deployed tool, scheduled collector, or authorization to perform a new
hardware experiment.

The three Python text files are the **exact bytes** of the scripts used on
Windows, including their original limitations. The four Java text files
are the original Ghidra replay sources. The .txt suffix deliberately keeps
the historical hardware-mutating script out of executable entry points
and production import discovery. The SHA256SUMS manifest and repository
test verify recovery of all seven sources. Do not edit historical snapshots;
a subsequent implementation belongs in a separately reviewed change.

## Offline verification

From repository root, run
`python -m pytest tools/thinkpad_fan/test_aps_direct_archive.py -q`.
The test reconstructs only the pure Python adapter and original fake-port
tests in a temporary directory, runs those four tests without Windows
drivers, and parses (does not import or execute) the historical live script.
It does not issue EC commands. The native repo gate covers this test.

Ghidra 12.2, CR16C:LE:16:default, BinaryLoader, noanalysis:
the original script names can be recovered by removing the .txt suffix
in an isolated offline replay directory. The binary input is the original
R17 FL2 payload, SHA256
`08faaa8146c65e96164a5e73cc21864c7fb7403ea774ad92055ff77f0579ab4e`;
the vendor binary is not redistributed here. Replay evidence and fixture
limitations are in the linked receipts. The Java sources contain the
original emulator guards and stubs, not a proof of live arbitration.

## Evidence and limits

- [Windows driver protocol](https://github.com/TeaShaman-cyber/local-lab/issues/289#issuecomment-7293153731)
- [Live status and XYZ replay](https://github.com/TeaShaman-cyber/local-lab/issues/289#issuecomment-7293684004)
- [First XYZ](https://github.com/TeaShaman-cyber/local-lab/issues/289#issuecomment-7293957083)
- [Burst qualification](https://github.com/TeaShaman-cyber/local-lab/issues/289#issuecomment-7294264403)
- [Reference calibration](https://github.com/TeaShaman-cyber/local-lab/issues/289#issuecomment-7294451005)
- [Manual-zero control](https://github.com/TeaShaman-cyber/local-lab/issues/289#issuecomment-7295014832)
- [Direct experiment and exact source identities](https://github.com/TeaShaman-cyber/local-lab/issues/289#issuecomment-7295259879)

The original experiment was explicitly authorized, bounded, and returned
control to BIOS. No service startup or automatic execution is added here.
The live script remains historical evidence: its watchdog was not tested
under real hardware failure, ambiguous transport prevents retry, the
inter-process restoration path is not a guarantee against OS failure,
and assertion-based checks are not suitable as production safety controls.
The shared APS queue and read-clear events remain ownership constraints.
A stale tach value and coincident spectral peak do not establish universal
RPM calibration. Raw machine telemetry, vendor drivers, and firmware
images are not included. Receipt hashes and paths are in the issue.

Rollback: revert this archival change. Existing collectors, control mode,
driver, service, and live device state are not modified by the archive.
