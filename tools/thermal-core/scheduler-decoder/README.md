# E490 offline scheduler trace qualification pilot

Issue [#386](https://github.com/TeaShaman-cyber/local-lab/issues/386).
The existing Rust controller does not depend on this diagnostic sidecar.
Read-only offline file inspection, no capture, driver, hardware or database I/O.

## Reproduce

From this directory use SDK 10.0.404, restore with the committed
`packages.lock.json` in locked mode, and publish the Windows x64 self-contained
app. CI preserves the dependency lock, source SHA and per-file hashes alongside
the artifact. NuGet package versions and content hashes are therefore pinned.

Run `e490-scheduler-decode.exe --self-test` for six synthetic structural checks.
Then `e490-scheduler-decode.exe --inspect <local.etl> <expected-sha256>`.
The pilot accepts at most 64 MiB; it holds the selected file open to prevent
write/delete sharing, verifies identity both before and after decoding, and
uses TraceEvent `FileOnly` (the default `MergeAll` can silently include sibling
ETLs that were not hash-checked). It emits only bounded aggregate JSON (no
process names, thread IDs or raw payload). Exit 0: structural candidate; 3: decoded but
not structurally qualified; 2: invalid input or decode failure.
A structural candidate is not a qualified off-CPU reconstruction: header
clock, loss counters, per-CPU chain and QPC ordering checks are necessary,
not sufficient. Same boot, target thread lifetime, window boundaries and
anchor uncertainty still require independent qualification against the
accepted Python oracle. No extrapolation to the earlier 371 us call.

## Source provenance

- [TraceEvent v4.0.2](https://github.com/microsoft/perfview/releases/tag/v4.0.2);
  [exact kernel parser](https://github.com/microsoft/perfview/blob/v4.0.2/src/TraceEvent/Parsers/KernelTraceEventParser.cs)
  and [ETW reader](https://github.com/microsoft/perfview/blob/v4.0.2/src/TraceEvent/ETWTraceEventSource.cs).
- [TRACE_LOGFILE_HEADER](https://learn.microsoft.com/en-us/windows/desktop/ETW/trace-logfile-header)
  and [WNODE_HEADER](https://learn.microsoft.com/en-us/windows/win32/etw/wnode-header):
  clock type and frequency, event/buffer loss fields.
- [.NET 10 SDK](https://dotnet.microsoft.com/en-us/download/dotnet/10.0):
  version 10.0.404, security patch 10.0.15 as of 2026-12-06.
- [Actual E490 TraceEvent pilot](https://github.com/TeaShaman-cyber/local-lab/issues/386#issuecomment-7455934592):
  18226 CSwitch v5, 11600 ReadyThread, zero reported events lost.
  The previously saved raw trace remains local.

No package install or PowerShell policy change on E490 is required.
