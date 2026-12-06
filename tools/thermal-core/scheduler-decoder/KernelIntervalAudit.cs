using System.Buffers.Binary;

internal sealed class KernelIntervalAudit
{
    private readonly int cpuCount;
    private readonly int pointerSize;
    private readonly long frequency;
    private readonly long windowStart;
    private readonly long windowEnd;
    private readonly int maxIntervals;
    private readonly bool collectIntervals;
    private readonly bool configurationValid;
    private readonly List<KernelInterval> intervals = [];

    public long DpcCount { get; private set; }
    public long ThreadedDpcCount { get; private set; }
    public long TimerDpcCount { get; private set; }
    public long IsrCount { get; private set; }
    public long Invalid { get; private set; }
    public long Dropped { get; private set; }
    public bool IsComplete => frequency > 0 && Invalid == 0 && Dropped == 0;
    public IReadOnlyList<KernelInterval> Intervals => intervals;

    public KernelIntervalAudit(
        int cpuCount,
        int pointerSize,
        long frequency,
        long windowStart,
        long windowEnd,
        int maxIntervals = 16_384,
        bool collectIntervals = true)
    {
        this.cpuCount = cpuCount;
        this.pointerSize = pointerSize;
        this.frequency = frequency;
        this.windowStart = windowStart;
        this.windowEnd = windowEnd;
        this.maxIntervals = maxIntervals;
        this.collectIntervals = collectIntervals;
        configurationValid = cpuCount > 0 && pointerSize is (4 or 8) &&
            frequency > 0 && windowStart >= 0 && windowEnd >= windowStart &&
            (!collectIntervals || (windowStart > 0 && windowEnd > windowStart)) &&
            maxIntervals > 0;

        if (!configurationValid)
            Invalid++;
    }

    public void Observe(
        string kind,
        long endQpc,
        int cpu,
        int version,
        int eventPointerSize,
        byte[] payload)
    {
        switch (kind)
        {
            case "DPC":
                DpcCount++;
                break;
            case "ThreadedDPC":
                ThreadedDpcCount++;
                break;
            case "TimerDPC":
                TimerDpcCount++;
                break;
            case "ISR":
                IsrCount++;
                break;
            default:
                Invalid++;
                return;
        }

        if (!configurationValid)
            return;

        if (cpu < 0 || cpu >= cpuCount || endQpc <= 0 ||
            eventPointerSize != pointerSize || version < 2 || payload is null)
        {
            Invalid++;
            return;
        }

        int minimumLength = (kind == "ISR" ? 16 : 12) + pointerSize - 4;
        if ((version == 2 && payload.Length != minimumLength) ||
            (version > 2 && payload.Length < minimumLength))
        {
            Invalid++;
            return;
        }

        long startQpc = BinaryPrimitives.ReadInt64LittleEndian(payload.AsSpan(0, 8));
        if (startQpc <= 0 || endQpc < startQpc)
        {
            Invalid++;
            return;
        }

        if (!collectIntervals || startQpc >= windowEnd || endQpc <= windowStart)
            return;

        if (intervals.Count >= maxIntervals)
        {
            Dropped++;
            return;
        }

        intervals.Add(new KernelInterval(kind, cpu, startQpc, endQpc));
    }
}

internal readonly record struct KernelInterval(
    string Kind,
    int Cpu,
    long StartQpc,
    long EndQpc);
