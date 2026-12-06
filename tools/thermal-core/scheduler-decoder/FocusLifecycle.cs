internal sealed class FocusLifecycle(int processId, int threadId)
{
    private readonly List<LifecycleEvent> processEvents = [];
    private readonly List<LifecycleEvent> threadEvents = [];

    public IReadOnlyList<LifecycleEvent> ProcessEvents => processEvents;
    public IReadOnlyList<LifecycleEvent> ThreadEvents => threadEvents;

    public bool ProcessBracketed => ExactlyOne(processEvents, "ProcessStart", "ProcessDCStart") &&
        ExactlyOne(processEvents, "ProcessStop", "ProcessDCStop") && Monotonic(processEvents);

    public bool ThreadBracketed => ExactlyOne(threadEvents, "ThreadStart", "ThreadDCStart") &&
        ExactlyOne(threadEvents, "ThreadStop", "ThreadDCStop") && Monotonic(threadEvents);

    public void ObserveProcess(string kind, int observedPid, long qpc)
    {
        if (observedPid == processId)
            Add(processEvents, kind, qpc);
    }

    public void ObserveThread(string kind, int observedPid, int observedTid, long qpc)
    {
        if (observedPid == processId && observedTid == threadId)
            Add(threadEvents, kind, qpc);
    }

    public bool AnchorBracketed(long before, long after) =>
        Brackets(processEvents, before, after) && Brackets(threadEvents, before, after);

    private static void Add(List<LifecycleEvent> events, string kind, long qpc)
    {
        if (qpc <= 0)
            throw new InvalidDataException("non-positive lifecycle QPC");
        if (events.Count > 0 && qpc < events[^1].Qpc)
            throw new InvalidDataException("non-monotonic lifecycle QPC");
        events.Add(new LifecycleEvent(kind, qpc));
    }

    private static bool ExactlyOne(
        List<LifecycleEvent> events, string first, string alternate)
    {
        return events.Count(e => e.Kind == first || e.Kind == alternate) == 1;
    }

    private static bool Monotonic(List<LifecycleEvent> events) =>
        events.Zip(events.Skip(1), (a, b) => b.Qpc >= a.Qpc).All(value => value);

    private static bool Brackets(List<LifecycleEvent> events, long before, long after)
    {
        var starts = events.Where(e => e.Kind is "ProcessStart" or "ProcessDCStart" or
            "ThreadStart" or "ThreadDCStart").ToArray();
        var ends = events.Where(e => e.Kind is "ProcessStop" or "ProcessDCStop" or
            "ThreadStop" or "ThreadDCStop").ToArray();
        return starts.Length == 1 && ends.Length == 1 &&
            starts[0].Qpc <= before && ends[0].Qpc >= after;
    }
}

internal readonly record struct LifecycleEvent(string Kind, long Qpc);
