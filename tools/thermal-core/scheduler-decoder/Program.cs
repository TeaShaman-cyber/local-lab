using System.Globalization;
using System.Security.Cryptography;
using System.Text.Json;
using Microsoft.Diagnostics.Tracing;

return Run(args);

static int Run(string[] args)
{
    if (args.Length == 1 && args[0] == "--self-test")
    {
        SelfTest.Run();
        return 0;
    }

    int? focusPid = null, focusTid = null;
    long? anchorFrequency = null, anchorBefore = null, anchorAfter = null;
    int parsedPid = 0, parsedTid = 0;
    long parsedFrequency = 0, parsedBefore = 0, parsedAfter = 0;
    bool hasFocus = args.Length == 10 &&
        args[3] == "--focus" && args[6] == "--anchor" &&
        int.TryParse(args[4], NumberStyles.None, CultureInfo.InvariantCulture, out parsedPid) &&
        int.TryParse(args[5], NumberStyles.None, CultureInfo.InvariantCulture, out parsedTid) &&
        long.TryParse(args[7], NumberStyles.None, CultureInfo.InvariantCulture, out parsedFrequency) &&
        long.TryParse(args[8], NumberStyles.None, CultureInfo.InvariantCulture, out parsedBefore) &&
        long.TryParse(args[9], NumberStyles.None, CultureInfo.InvariantCulture, out parsedAfter) &&
        parsedPid > 0 && parsedTid > 0 && parsedFrequency > 0 &&
        parsedBefore >= 0 && parsedAfter >= parsedBefore;

    if (hasFocus)
    {
        focusPid = parsedPid;
        focusTid = parsedTid;
        anchorFrequency = parsedFrequency;
        anchorBefore = parsedBefore;
        anchorAfter = parsedAfter;
    }

    if ((args.Length != 3 && !hasFocus) || args[0] != "--inspect" ||
        args[2].Length != 64 || !args[2].All(Uri.IsHexDigit))
    {
        Console.Error.WriteLine(
            "Usage: --self-test | --inspect <local.etl> <expected-sha256> [--focus <pid> <tid> --anchor <frequency> <before> <after>]");
        return 2;
    }

    try
    {
        using var file = File.OpenRead(args[1]);
        if (file.Length == 0 || file.Length > 64L * 1024 * 1024)
            throw new InvalidDataException("trace outside pilot size limit");
        string hash = Convert.ToHexString(SHA256.HashData(file)).ToLowerInvariant();
        if (!hash.Equals(args[2], StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("trace hash mismatch");

        // FileOnly is essential: the default MergeAll also opens unverified sibling ETLs.
        using var source = new ETWTraceEventSource(args[1], TraceEventSourceType.FileOnly);
        var audit = new SwitchAudit(source.NumberOfProcessors);
        var focus = hasFocus ? new FocusLifecycle(focusPid!.Value, focusTid!.Value) : null;
        long ready = 0, starts = 0, stops = 0, rundownStarts = 0;
        long? qpcMin = null, qpcMax = null;
        DateTime? bootTime = null, traceStart = null, traceEnd = null;
        int? clockType = null, headerEventsLost = null, buffersLost = null, headerCpuCount = null;
        long? frequency = null;
        long headers = 0;

        source.Kernel.EventTraceHeader += e =>
        {
            headers++;
            clockType = e.ReservedFlags;
            frequency = e.PerfFreq;
            buffersLost = e.BuffersLost;
            headerEventsLost = e.EventsLost;
            headerCpuCount = e.NumberOfProcessors;
            bootTime = e.BootTime;
            traceStart = e.StartTime;
            traceEnd = e.EndTime;
        };
        source.Kernel.ThreadCSwitch += e =>
        {
            long qpc = Qpc(e);
            audit.Observe(qpc, e.ProcessorNumber, e.OldThreadID,
                e.NewThreadID, e.Version, e.EventDataLength);
            qpcMin = Math.Min(qpcMin ?? qpc, qpc);
            qpcMax = Math.Max(qpcMax ?? qpc, qpc);
        };
        source.Kernel.DispatcherReadyThread += _ => ready++;
        source.Kernel.ThreadStart += _ => starts++;
        source.Kernel.ThreadStop += _ => stops++;
        source.Kernel.ThreadDCStart += _ => rundownStarts++;

        if (focus is not null)
        {
            source.Kernel.ProcessStart += e => focus.ObserveProcess("ProcessStart", e.ProcessID, Qpc(e));
            source.Kernel.ProcessStop += e => focus.ObserveProcess("ProcessStop", e.ProcessID, Qpc(e));
            source.Kernel.ProcessDCStart += e => focus.ObserveProcess("ProcessDCStart", e.ProcessID, Qpc(e));
            source.Kernel.ProcessDCStop += e => focus.ObserveProcess("ProcessDCStop", e.ProcessID, Qpc(e));
            source.Kernel.ThreadStart += e => focus.ObserveThread("ThreadStart", e.ProcessID, e.ThreadID, Qpc(e));
            source.Kernel.ThreadStop += e => focus.ObserveThread("ThreadStop", e.ProcessID, e.ThreadID, Qpc(e));
            source.Kernel.ThreadDCStart += e => focus.ObserveThread("ThreadDCStart", e.ProcessID, e.ThreadID, Qpc(e));
            source.Kernel.ThreadDCStop += e => focus.ObserveThread("ThreadDCStop", e.ProcessID, e.ThreadID, Qpc(e));
        }

        bool processed = source.Process();
        file.Position = 0;
        string hashAfter = Convert.ToHexString(SHA256.HashData(file)).ToLowerInvariant();
        if (!hashAfter.Equals(hash, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("trace changed during inspection");

        bool clockCandidate = headers == 1 && clockType == 1 && frequency > 0;
        bool noReportedLoss = headers == 1 && buffersLost == 0 &&
            headerEventsLost == 0 && source.EventsLost == 0;
        bool candidate = processed && clockCandidate && noReportedLoss &&
            headerCpuCount == source.NumberOfProcessors && audit.IsConsistent;
        bool anchorMatches = hasFocus && anchorFrequency == frequency &&
            qpcMin <= anchorBefore && anchorAfter <= qpcMax;
        bool lifetimeBracketed = focus is not null &&
            focus.ProcessBracketed && focus.ThreadBracketed &&
            focus.AnchorBracketed(anchorBefore!.Value, anchorAfter!.Value);
        bool correlationCandidate = candidate && anchorMatches && lifetimeBracketed;

        Console.WriteLine(JsonSerializer.Serialize(new
        {
            schema = "e490.scheduler.audit.v1",
            sha256 = hash,
            size_bytes = file.Length,
            processed,
            headers,
            clock_type = clockType,
            qpc_frequency = frequency,
            boot_time_local = bootTime?.ToString("O", CultureInfo.InvariantCulture),
            trace_start_local = traceStart?.ToString("O", CultureInfo.InvariantCulture),
            trace_end_local = traceEnd?.ToString("O", CultureInfo.InvariantCulture),
            header_events_lost = headerEventsLost,
            buffers_lost = buffersLost,
            events_lost = source.EventsLost,
            header_cpu_count = headerCpuCount,
            source_cpu_count = source.NumberOfProcessors,
            cswitch = audit.Count,
            version5 = audit.Version5,
            ready,
            starts,
            stops,
            rundown_starts = rundownStarts,
            cpu_coverage = audit.CpuCoverage,
            invalid = audit.Invalid,
            chain_breaks = audit.ChainBreaks,
            backwards = audit.Backwards,
            min_qpc = qpcMin,
            max_qpc = qpcMax,
            structural_candidate = candidate,
            focus_pid = focusPid,
            focus_tid = focusTid,
            focus_process_events = focus?.ProcessEvents,
            focus_thread_events = focus?.ThreadEvents,
            focus_process_lifetime_bracketed = focus?.ProcessBracketed ?? false,
            focus_thread_lifetime_bracketed = focus?.ThreadBracketed ?? false,
            anchor_frequency = anchorFrequency,
            anchor_before = anchorBefore,
            anchor_after = anchorAfter,
            anchor_width_ticks = hasFocus ? anchorAfter - anchorBefore : null,
            anchor_frequency_matches_header = hasFocus && anchorFrequency == frequency,
            anchor_inside_trace = anchorMatches,
            anchor_lifetime_bracketed = lifetimeBracketed,
            correlation_candidate = correlationCandidate,
            same_boot_verified = false,
            interval_qualified = false
        }));
        return hasFocus ? (correlationCandidate ? 0 : 4) : (candidate ? 0 : 3);
    }
    catch (Exception e)
    {
        // Do not expose paths or raw event payloads in diagnostic errors.
        Console.Error.WriteLine("Decode failed: " + e.GetType().Name);
        return 2;
    }
}

static long Qpc(TraceEvent e)
{
#pragma warning disable CS0618
    return e.TimeStampQPC;
#pragma warning restore CS0618
}
