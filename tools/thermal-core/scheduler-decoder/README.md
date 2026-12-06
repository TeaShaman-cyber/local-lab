# E490 offline scheduler trace qualification pilot

Issue [#386](https://github.com/TeaShaman-cyber/local-lab/issues/386).
The existing Rust controller does not depend on this diagnostic sidecar.
Read-only offline file inspection, no capture, driver, hardware or database I/O.

## Reproduce

From this directory use SDK 10.0.404, restore with the committed
`packages.lock.json` in locked mode, and publish the Windows x64 self-contained
app. CI preserves the dependency lock, source SHA and per-file hashes alongside
the artifact. NuGet package versions and content hashes are therefore pinned.

Run `e490-scheduler-decode.exe --self-test` for fourteen synthetic structural,
lifecycle, focus-identity and DPC/ISR checks. Then
`e490-scheduler-decode.exe --inspect <local.etl> <expected-sha256>`.
For a known clock anchor and exact process/thread identity, append
`--focus <pid> <tid> --anchor <frequency> <before-ticks> <after-ticks>`.
To extract bounded span evidence around that anchor, append
`--window <before-ticks> <after-ticks>` (at most five seconds on either side).
The pilot accepts at most 64 MiB; it holds the selected file open to prevent
write/delete sharing, verifies identity both before and after decoding, and
uses TraceEvent `FileOnly` (the default `MergeAll` can silently include sibling
ETLs that were not hash-checked). It emits bounded aggregate JSON and only
process/thread lifecycle events matching the explicitly supplied PID/TID; no
process names, unrelated thread IDs or raw payload. Window mode adds target-only
CSwitch transitions (the other TID is redacted to zero), exact target ReadyThread
events, and DPC/ThreadedDPC/TimerDPC/ISR intervals intersecting the requested
window. DPC/ISR start QPC is read from the first eight payload bytes
(`InitialTimeQPC` in the pinned parser); event-header QPC is the interval end.
No routine address or raw payload is emitted. Each event collection is capped
at 16,384 entries; truncation, unknown identity, invalid event version or
payload length makes span evidence unqualified. DPC/ISR intervals are not
summed as disjoint time: the Python reference unions same-CPU overlaps with the
focus thread's scheduled intervals.

Exit 0: structural candidate (or correlation candidate when an anchor is
supplied; span-evidence candidate when a window is supplied); 3: decoded but
not structurally qualified; 4: structure valid but supplied anchor/lifetime or
bounded span evidence not qualified; 2: invalid input or decode failure.
A structural candidate is not a qualified off-CPU reconstruction: header
clock, loss counters, per-CPU chain and QPC ordering checks are necessary,
not sufficient. The optional focus mode checks matching process/thread start
and stop events and brackets the supplied QPC anchor; compare the reported ETL
boot time to the host boot time independently before setting same-boot provenance.
Window extraction requires the entire requested window to be bracketed by CSwitch events on every CPU and by the verified process/thread lifetime. It is still only evidence collection. The accepted Python oracle
checks call-span uncertainty, scheduler wait, and DPC/ISR overlap; its
`scheduled_unattributed` remainder is not proof of instruction execution.
No extrapolation to the earlier 371 us call.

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

## ISR layout discovery (E490, 2026-12-06)

The hash-pinned clock-bridge ETL (SHA256
467cce4167f6cf7738fa06884614e8e4498ea5201d19236f1d48516c1448847e)
contains 799 opcode-50 ISR v2 x64 events of 24 bytes, 182 opcode-67 ISR
v2 x64 events of 20 bytes, 2183 opcode-68 DPC events and 27 opcode-69
TimerDPC events of 16 bytes. An independent aggregate probe using the
previously verified TraceEvent 4.0.2 binaries reproduced these counts.
The previous decoder rejected exactly 799 events (exit 4). The official
[ISR documentation](https://learn.microsoft.com/en-us/windows/desktop/ETW/isr)
describes opcode 67; the [pinned TraceEvent parser](https://github.com/microsoft/perfview/blob/v4.0.2/src/TraceEvent/Parsers/KernelTraceEventParser.cs)
registers both 67 and 50 and uses InitialTimeQPC at offset zero. Opcode 50
is accepted only for the observed v2 x64 24-byte layout. The extra field
is not interpreted. Other opcode/version/size combinations are rejected
under the applicable checks; aggregate rejection categories are bounded
and contain no raw payload, IDs, or routine addresses.
