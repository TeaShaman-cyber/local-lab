# E490 scheduler interval test oracle — provisional, 2026-12-06

Coordination: https://github.com/TeaShaman-cyber/local-lab/issues/386
Prior actual TraceEvent pilot: https://github.com/TeaShaman-cyber/local-lab/issues/386#issuecomment-7455934592

This independent offline Python reference is **not** a production ETL decoder.
It supplies deterministic expected outcomes for qualification of the Windows
TraceEvent decoder and observer-span correlation. It does not read ETL,
communicate with hardware, or access the Warehouse. No E490/L14 runtime changes.

## Scheduler occupancy contract

Input: CSwitch events in per-CPU delivery order, loss counters, verified QPC
clock type and frequency matching a separately verified anchor, processor
topology and same-boot provenance, one verified non-idle thread instance and
a window inside its lifetime. The input provenance and lifetime must be
established upstream; the oracle cannot do that. Flat CPU numbering only.

Require both boundaries bracketed on every CPU, nondecreasing raw QPC ticks
and old/new chain consistency. Reject missing CPU coverage, reported/unknown
loss and overlapping target occupancy on different CPUs. Clip half-open
intervals to the window. The original occupancy result partitions time into
scheduled and not-scheduled ticks; it does not infer blocked versus ready-to-run
or actual instruction execution. Zero-duration switches are permitted.
Conservative rejection of sparse CPUs trades coverage for avoiding fabricated
attribution. Zero reported losses and chain consistency do not prove absolute
trace completeness.

## Observer-span correlation contract

SpanWindow represents uncertain QPC boundaries for one Rust Instant-relative
call. The Instant origin is bracketed by two QPC reads; each call boundary is
therefore an interval, not an exact timestamp. Possible overlap uses the outer
window; guaranteed overlap uses the inner window.

The model accepts only focus-thread CSwitch transitions, target ReadyThread
events, and same-CPU DPC/ISR intervals. It rejects an unclosed focus run, a
ReadyThread event while the target is running, a ReadyThread event without a
preceding switch-out or following switch-in, and multiple ReadyThread events
paired to the same switch-in.

Outputs are separate conservative bounds for:
- scheduled ticks and off-CPU ticks;
- DPC/ISR time overlapping the focus thread's scheduled intervals;
- scheduled time not covered by observed DPC/ISR intervals.

DPC/ISR overlaps are unioned per CPU before calculating preempted time, so
nested/overlapping interrupt intervals are not double-counted. Events on a
different CPU do not preempt the focus thread. The scheduled remainder is
**unattributed time**, not proof of instruction execution: other interrupt,
hypervisor, firmware or platform activity may not be represented by the
captured DPC/ISR events. These bounds do not by themselves establish the cause
of the earlier 371 us IOCTL.

## Join a one-shot Rust observer receipt to ETW

correlate_observer.py consumes the text receipt emitted by e490-observe and
the JSON audit emitted by e490-scheduler-decode. It does not open ETL files,
access hardware, or infer physical fan measurements.

Example from tools/thermal-core:

    python scheduler-oracle/correlate_observer.py \
      --receipt observer-receipt.txt \
      --audit observer-window-audit.json \
      --expected-boot-time "2026-12-05T11:09:01.5000000+02:00" \
      --output observer-correlation.json

The expected boot time must come from an independent OS read, such as
Win32_OperatingSystem.LastBootUpTime. Without either that external match or
an explicit decoder same_boot_verified flag, the report remains
analysis_candidate=false.

The join rejects PID/TID, QPC frequency, anchor and capture-window mismatches.
It maps each Instant-relative nanosecond call boundary into conservative QPC
tick bounds, then invokes the existing scheduler oracle for every call and
the overall observation. Per-call output separates off-CPU time, same-CPU
DPC/ISR overlap, other-CPU interrupt overlap and unattributed scheduled time.
The output always sets physical_measurement_qualified=false.
analysis_candidate means only that the per-call scheduler correlation inputs
passed; it does not upgrade decoder interval_qualified or physical measurement
qualification.

CLI file arguments are untrusted: their canonical paths are resolved and
restricted to the invocation working directory. Symlinks escaping that
directory are rejected, and output cannot overwrite either input. Run the
command from a workspace containing the receipt and audit files.

Exit codes: 0 candidate correlation, 4 partial/unqualified evidence,
2 malformed or mismatched inputs. The command is offline and read-only.

## Provenance

- Microsoft TRACE_LOGFILE_HEADER: https://learn.microsoft.com/en-us/windows/desktop/ETW/trace-logfile-header — clock type, performance frequency, buffer loss. BootTime is only supported for Global Logger sessions; not a universal boot identity.
- Microsoft WNODE_HEADER: https://learn.microsoft.com/en-us/windows/win32/etw/wnode-header — ReservedFlags=1 denotes QPC, timestamp scale derives from PerfFreq.
- Microsoft EVENT_TRACE_LOGFILEW: https://learn.microsoft.com/en-us/windows/win32/api/evntrace/ns-evntrace-event_trace_logfilew — raw versus converted timestamps.
- Microsoft TraceProcessing ContextSwitch: https://learn.microsoft.com/en-us/dotnet/api/microsoft.windows.eventtracing.cpu.contextswitch?view=trace-processor-dotnet-1.0 — switch-in/out semantics.
- TraceEvent v4.0.2 kernel parser: https://github.com/microsoft/perfview/blob/v4.0.2/src/TraceEvent/Parsers/KernelTraceEventParser.cs — DPCTraceData.InitialTimeQPC and ISRTraceData.InitialTimeQPC are read from payload offset zero; TimeStampQPC is the event end. The decoder validates pointer-size-aware payload lengths and does not export routine addresses or raw payloads.

## Reproduce

From tools/thermal-core, run:

    python -B -m unittest discover -s scheduler-oracle -v
    ruff check scheduler-oracle
    ruff format --check scheduler-oracle

The current suite has 55 standard-library tests (32 scheduler-oracle tests and
23 observer-receipt correlation tests). CI pins Ruff 0.17.3 for the
scheduler oracle. The Windows decoder has separate synthetic tests for
payload layout, process/thread identity, bounded event collection and
truncation. Real ETL qualification and project CI acceptance remain separate.
