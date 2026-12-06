# E490 scheduler interval test oracle — provisional, 2026-12-06

Coordination: https://github.com/TeaShaman-cyber/local-lab/issues/386
Prior actual TraceEvent pilot: https://github.com/TeaShaman-cyber/local-lab/issues/386#issuecomment-7455934592

This independent offline Python reference is **not** a production ETL decoder.
It supplies synthetic expected outcomes for qualification of the future Windows
decoder/importer. It does not read ETL, communicate with hardware, or access
the Warehouse. No E490/L14 runtime changes.

## Contract

Input: CSwitch events in per-CPU delivery order, loss counters, verified QPC
clock type and frequency matching a separately verified anchor, processor
topology and same-boot provenance, one verified non-idle thread instance and
a window inside its lifetime. The input provenance and lifetime must be
established upstream; the oracle cannot do that. Flat CPU numbering only.

Require both boundaries bracketed on every CPU, nondecreasing raw QPC ticks
and old/new chain consistency. Reject missing CPU coverage, reported/unknown
loss and overlapping target occupancy on different CPUs. Clip half-open
intervals to the window. Output partitions the interval into scheduled and
not-scheduled ticks, not blocked versus ready-to-run, or actual instruction
execution versus interrupt/DPC activity. Zero-duration switches are permitted.
Conservative rejection of sparse CPUs trades coverage for avoiding fabricated
attribution. Zero reported losses and chain consistency do not prove absolute
trace completeness.

## Provenance

- Microsoft TRACE_LOGFILE_HEADER: https://learn.microsoft.com/en-us/windows/desktop/ETW/trace-logfile-header — clock type, performance frequency, buffer loss. BootTime is only supported for Global Logger sessions; not a universal boot identity.
- Microsoft WNODE_HEADER: https://learn.microsoft.com/en-us/windows/win32/etw/wnode-header — ReservedFlags=1 denotes QPC, timestamp scale derives from PerfFreq.
- Microsoft EVENT_TRACE_LOGFILEW: https://learn.microsoft.com/en-us/windows/win32/api/evntrace/ns-evntrace-event_trace_logfilew — raw versus converted timestamps.
- Microsoft TraceProcessing ContextSwitch: https://learn.microsoft.com/en-us/dotnet/api/microsoft.windows.eventtracing.cpu.contextswitch?view=trace-processor-dotnet-1.0 — switch-in/out semantics.

## Reproduce

Run from this directory: `python3 -B -m unittest -v` (standard library only).
The initial offline TDD checkpoint reported missing module RED and 18 tests
GREEN. The source and tests were recovered from the saved chat-local artifact
and rerun on exe.dev. Real ETL qualification and project CI acceptance remain
separate. Next validate against the hash-pinned E490 ETL and a controlled known
thread lifetime. Do not attribute the earlier 371 us call to an unrelated trace.
