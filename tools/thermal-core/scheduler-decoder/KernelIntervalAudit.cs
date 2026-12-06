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
    private readonly Dictionary<string, long> rejectedLayouts = new();
    public IReadOnlyDictionary<string, long> RejectedLayouts => rejectedLayouts;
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
        byte[] payload,
        int opcode)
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
            Reject(kind, opcode, version, eventPointerSize, payload?.Length ?? -1, "header");
            return;
        }

        // TraceEvent registers both ISR opcodes. Opcode 50 carries an
        // additional 32-bit field; observed on E490 in v2 x64 traces.
        int baseLength = (kind, opcode) switch
        {
            ("ISR", 50) => 20,
            ("ISR", 67) => 16,
            ("DPC", 68) => 12,
            ("ThreadedDPC", 66) => 12,
            ("TimerDPC", 69) => 12,
            _ => 0
        };
        if (baseLength == 0)
        {
            Reject(kind, opcode, version, eventPointerSize, payload.Length, "opcode");
            return;
        }
        // The extra layout is qualified only for the observed v2 x64 case.
        if (opcode == 50 && (version != 2 || pointerSize != 8))
        {
            Reject(kind, opcode, version, eventPointerSize, payload.Length, "unqualified-layout");
            return;
        }
        int minimumLength = baseLength + pointerSize - 4;
        if ((version == 2 && payload.Length != minimumLength) ||
            (version > 2 && payload.Length < minimumLength))
        {
            Reject(kind, opcode, version, eventPointerSize, payload.Length, "length");
            return;
        }

        long startQpc = BinaryPrimitives.ReadInt64LittleEndian(payload.AsSpan(0, 8));
        if (startQpc <= 0 || endQpc < startQpc)
        {
            Reject(kind, opcode, version, eventPointerSize, payload.Length, "clock");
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

    private void Reject(string kind, int opcode, int version, int pointer, int length, string reason)
    {
        Invalid++;
        string key = $"{kind}/{opcode}/v{version}/p{pointer}/len{length}/{reason}";
        if (!rejectedLayouts.ContainsKey(key) && rejectedLayouts.Count >= 64)
            key = "other";
        rejectedLayouts[key] = rejectedLayouts.GetValueOrDefault(key) + 1;
    }
}

internal readonly record struct KernelInterval(
    string Kind,
    int Cpu,
    long StartQpc,
    long EndQpc);
