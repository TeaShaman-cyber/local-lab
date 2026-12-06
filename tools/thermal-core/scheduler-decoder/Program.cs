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

    if (args.Length != 3 || args[0] != "--inspect" ||
        args[2].Length != 64 || !args[2].All(Uri.IsHexDigit))
    {
        Console.Error.WriteLine("Usage: --self-test | --inspect <local.etl> <expected-sha256>");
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
        long ready = 0, starts = 0, stops = 0, rundownStarts = 0, headers = 0;
        int? clockType = null, headerEventsLost = null, buffersLost = null, headerCpuCount = null;
        long? frequency = null;
        source.Kernel.EventTraceHeader += e =>
        {
            headers++;
            clockType = e.ReservedFlags;
            frequency = e.PerfFreq;
            buffersLost = e.BuffersLost;
            headerEventsLost = e.EventsLost;
            headerCpuCount = e.NumberOfProcessors;
        };
        source.Kernel.ThreadCSwitch += e =>
        {
            // The API discourages absolute QPC for ordinary display; this
            // diagnostic needs exact ticks for independent clock correlation.
#pragma warning disable CS0618
            audit.Observe(e.TimeStampQPC, e.ProcessorNumber, e.OldThreadID,
                e.NewThreadID, e.Version, e.EventDataLength);
#pragma warning restore CS0618
        };
        source.Kernel.DispatcherReadyThread += _ => ready++;
        source.Kernel.ThreadStart += _ => starts++;
        source.Kernel.ThreadStop += _ => stops++;
        source.Kernel.ThreadDCStart += _ => rundownStarts++;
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
        Console.WriteLine(JsonSerializer.Serialize(new
        {
            schema = "e490.scheduler.audit.v1",
            sha256 = hash, size_bytes = file.Length,
            processed, headers, clock_type = clockType, qpc_frequency = frequency,
            header_events_lost = headerEventsLost, buffers_lost = buffersLost,
            events_lost = source.EventsLost, header_cpu_count = headerCpuCount,
            source_cpu_count = source.NumberOfProcessors,
            cswitch = audit.Count, version5 = audit.Version5,
            ready, starts, stops, rundown_starts = rundownStarts,
            cpu_coverage = audit.CpuCoverage, invalid = audit.Invalid,
            chain_breaks = audit.ChainBreaks, backwards = audit.Backwards,
            min_qpc = audit.MinQpc, max_qpc = audit.MaxQpc,
            structural_candidate = candidate,
            same_boot_verified = false, thread_lifetime_verified = false,
            interval_qualified = false
        }));
        return candidate ? 0 : 3;
    }
    catch (Exception e)
    {
        // Do not expose paths or raw event payloads in diagnostic errors.
        Console.Error.WriteLine("Decode failed: " + e.GetType().Name);
        return 2;
    }
}
