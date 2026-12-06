internal sealed class FocusTraceAudit
{
    private readonly int cpuCount;
    private readonly int processId;
    private readonly int threadId;
    private readonly long windowStart;
    private readonly long windowEnd;
    private readonly int maxEvents;
    private readonly bool configurationValid;
    private readonly List<FocusSwitchRecord> switches = [];
    private readonly List<ReadyEventRecord> ready = [];
    private long lastSwitchQpc;
    private long lastReadyQpc;

    public FocusTraceAudit(
        int cpuCount,
        int processId,
        int threadId,
        long windowStart,
        long windowEnd,
        int maxEvents = 16_384)
    {
        this.cpuCount = cpuCount;
        this.processId = processId;
        this.threadId = threadId;
        this.windowStart = windowStart;
        this.windowEnd = windowEnd;
        this.maxEvents = maxEvents;
        configurationValid = cpuCount > 0 && processId > 0 && threadId > 0 &&
            windowStart > 0 && windowEnd > windowStart && maxEvents > 0;
        if (!configurationValid)
            Invalid++;
    }

    public long Invalid { get; private set; }
    public long IdentityMismatches { get; private set; }
    public long Dropped { get; private set; }
    public bool IsComplete => configurationValid && Invalid == 0 &&
        IdentityMismatches == 0 && Dropped == 0;
    public IReadOnlyList<FocusSwitchRecord> Switches => switches;
    public IReadOnlyList<ReadyEventRecord> ReadyEvents => ready;

    public void ObserveSwitch(
        long qpc,
        int cpu,
        int oldProcessId,
        int oldThreadId,
        int newProcessId,
        int newThreadId)
    {
        if (!configurationValid)
            return;

        bool oldFocus = oldThreadId == threadId;
        bool newFocus = newThreadId == threadId;
        if (!oldFocus && !newFocus)
            return;

        if ((oldFocus && oldProcessId != processId) ||
            (newFocus && newProcessId != processId))
        {
            IdentityMismatches++;
            return;
        }

        if (oldFocus && newFocus || qpc <= 0 || qpc < lastSwitchQpc ||
            cpu < 0 || cpu >= cpuCount)
        {
            Invalid++;
            return;
        }

        lastSwitchQpc = qpc;
        if (switches.Count >= maxEvents)
        {
            Dropped++;
            return;
        }

        // The other thread ID is intentionally redacted to zero.
        switches.Add(new FocusSwitchRecord(
            qpc,
            cpu,
            oldFocus ? threadId : 0,
            newFocus ? threadId : 0));
    }

    public void ObserveReady(long qpc, int cpu, int awakenedProcessId, int awakenedThreadId)
    {
        if (!configurationValid || awakenedThreadId != threadId ||
            qpc < windowStart || qpc > windowEnd)
            return;

        if (awakenedProcessId != processId)
        {
            IdentityMismatches++;
            return;
        }

        if (qpc <= 0 || qpc < lastReadyQpc || cpu < 0 || cpu >= cpuCount)
        {
            Invalid++;
            return;
        }

        lastReadyQpc = qpc;
        if (ready.Count >= maxEvents)
        {
            Dropped++;
            return;
        }

        ready.Add(new ReadyEventRecord(qpc, cpu, threadId));
    }
}

internal readonly record struct FocusSwitchRecord(
    long Qpc,
    int Cpu,
    int Old,
    int New);

internal readonly record struct ReadyEventRecord(
    long Qpc,
    int Cpu,
    int Tid);
