internal sealed class SwitchAudit(int cpuCount)
{
    private readonly Dictionary<int, (long Qpc, int Thread)> last = new();
    private readonly Dictionary<int, long> first = new();
    public long Count { get; private set; }
    public long Version5 { get; private set; }
    public long Invalid { get; private set; }
    public long ChainBreaks { get; private set; }
    public long Backwards { get; private set; }
    public long? MinQpc { get; private set; }
    public long? MaxQpc { get; private set; }
    public int CpuCoverage => last.Count;
    public bool IsConsistent => cpuCount > 0 && CpuCoverage == cpuCount &&
        Invalid == 0 && ChainBreaks == 0 && Backwards == 0;

    public bool CoversWindow(long start, long end) =>
        IsConsistent && start > 0 && start < end &&
        first.All(pair => pair.Value <= start && last[pair.Key].Qpc >= end);

    public void Observe(long qpc, int cpu, int oldThread, int newThread, int version, int length)
    {
        Count++;
        if (version == 5)
            Version5++;
        if (version != 5 || length < 24 || qpc <= 0 ||
            cpu < 0 || cpu >= cpuCount || oldThread < 0 || newThread < 0)
        {
            Invalid++;
            return;
        }

        MinQpc = Math.Min(MinQpc ?? qpc, qpc);
        MaxQpc = Math.Max(MaxQpc ?? qpc, qpc);
        if (last.TryGetValue(cpu, out var previous))
        {
            if (previous.Qpc > qpc)
                Backwards++;
            if (previous.Thread != oldThread)
                ChainBreaks++;
        }

        first.TryAdd(cpu, qpc);
        last[cpu] = (qpc, newThread);
    }
}
