using System.Buffers.Binary;

internal static class SelfTest
{
    public static void Run()
    {
        var ok = new SwitchAudit(2);
        ok.Observe(100, 0, 1, 7, 5, 24);
        ok.Observe(101, 1, 2, 3, 5, 24);
        ok.Observe(110, 0, 7, 1, 5, 24);
        ok.Observe(110, 1, 3, 7, 5, 24);
        Require(ok.Count == 4 && ok.Version5 == 4 && ok.CpuCoverage == 2);
        Require(ok.MinQpc == 100 && ok.MaxQpc == 110 && ok.IsConsistent);
        Require(ok.CoversWindow(101, 110));
        Require(!ok.CoversWindow(100, 110));
        Require(!ok.CoversWindow(101, 111));
        Require(!ok.CoversWindow(110, 101));

        var broken = new SwitchAudit(1);
        broken.Observe(100, 0, 1, 7, 5, 24);
        broken.Observe(101, 0, 8, 1, 5, 24);
        Require(broken.ChainBreaks == 1 && !broken.IsConsistent);

        var backward = new SwitchAudit(1);
        backward.Observe(100, 0, 1, 7, 5, 24);
        backward.Observe(99, 0, 7, 1, 5, 24);
        Require(backward.Backwards == 1 && !backward.IsConsistent);

        var partial = new SwitchAudit(2);
        partial.Observe(100, 0, 1, 7, 5, 24);
        Require(partial.CpuCoverage == 1 && !partial.IsConsistent);

        var invalid = new SwitchAudit(1);
        invalid.Observe(100, 1, 1, 7, 5, 24);
        invalid.Observe(100, 0, -1, 7, 5, 24);
        invalid.Observe(100, 0, 1, 7, 5, 23);
        invalid.Observe(0, 0, 1, 7, 5, 24);
        invalid.Observe(100, 0, 1, 7, 4, 24);
        Require(invalid.Invalid == 5 && !invalid.IsConsistent);
        Require(!new SwitchAudit(1).IsConsistent);

        var focus = new FocusLifecycle(10, 20);
        focus.ObserveProcess("ProcessStart", 10, 90);
        focus.ObserveThread("ThreadStart", 10, 20, 95);
        focus.ObserveThread("ThreadStart", 10, 21, 96);
        focus.ObserveThread("ThreadStop", 11, 20, 104);
        focus.ObserveThread("ThreadStop", 10, 20, 105);
        focus.ObserveProcess("ProcessStop", 10, 110);
        Require(focus.ProcessBracketed && focus.ThreadBracketed);
        Require(focus.AnchorBracketed(100, 102));
        Require(!focus.AnchorBracketed(94, 102));
        Require(!focus.AnchorBracketed(100, 106));
        Require(focus.ProcessEvents.Count == 2 && focus.ThreadEvents.Count == 2);

        var incomplete = new FocusLifecycle(10, 20);
        incomplete.ObserveProcess("ProcessStart", 10, 90);
        incomplete.ObserveThread("ThreadStart", 10, 20, 95);
        incomplete.ObserveProcess("ProcessStop", 10, 110);
        Require(incomplete.ProcessBracketed && !incomplete.ThreadBracketed);
        Require(!incomplete.AnchorBracketed(100, 102));

        var kernel = new KernelIntervalAudit(2, 8, 10_000_000, 100, 300);
        kernel.Observe("DPC", 200, 0, 2, 8, Payload(150, 16), 68);
        kernel.Observe("ISR", 250, 1, 2, 8, Payload(240, 20), 67);
        kernel.Observe("TimerDPC", 350, 1, 2, 8, Payload(310, 16), 69);
        Require(kernel.IsComplete && kernel.Invalid == 0 && kernel.Dropped == 0);
        Require(kernel.DpcCount == 1 && kernel.IsrCount == 1 && kernel.TimerDpcCount == 1);
        Require(kernel.Intervals.Count == 2);
        Require(kernel.Intervals[0] == new KernelInterval("DPC", 0, 150, 200));
        Require(kernel.Intervals[1] == new KernelInterval("ISR", 1, 240, 250));

        var badKernel = new KernelIntervalAudit(1, 8, 10_000_000, 100, 300);
        badKernel.Observe("DPC", 99, 0, 2, 8, Payload(100, 16), 68);
        badKernel.Observe("ISR", 200, 0, 2, 8, Payload(150, 19), 67);
        badKernel.Observe("DPC", 200, 1, 2, 8, Payload(150, 16), 68);
        badKernel.Observe("DPC", 200, 0, 1, 8, Payload(150, 16), 68);
        Require(badKernel.Invalid == 4 && !badKernel.IsComplete);

        var bounded = new KernelIntervalAudit(1, 8, 10_000_000, 100, 300, 1);
        bounded.Observe("DPC", 200, 0, 2, 8, Payload(150, 16), 68);
        bounded.Observe("ISR", 250, 0, 2, 8, Payload(240, 20), 67);
        Require(bounded.Intervals.Count == 1 && bounded.Dropped == 1 && !bounded.IsComplete);

        var isrLayouts = new KernelIntervalAudit(1, 8, 10_000_000, 100, 300);
        isrLayouts.Observe("ISR", 200, 0, 2, 8, Payload(150, 24), 50);
        isrLayouts.Observe("ISR", 200, 0, 2, 8, Payload(150, 20), 67);
        Require(isrLayouts.IsComplete && isrLayouts.Intervals.Count == 2);
        isrLayouts.Observe("ISR", 200, 0, 2, 8, Payload(150, 20), 50);
        isrLayouts.Observe("ISR", 200, 0, 2, 8, Payload(150, 24), 67);
        isrLayouts.Observe("ISR", 200, 0, 2, 8, Payload(150, 24), 99);
        isrLayouts.Observe("ISR", 200, 0, 3, 8, Payload(150, 24), 50);
        Require(!isrLayouts.IsComplete && isrLayouts.Invalid == 4);
        Require(isrLayouts.RejectedLayouts.Values.Sum() == 4);

        var focusTrace = new FocusTraceAudit(2, 10, 20, 100, 200);
        focusTrace.ObserveSwitch(90, 0, 10, 30, 10, 20);
        focusTrace.ObserveSwitch(120, 0, 10, 20, 10, 30);
        focusTrace.ObserveReady(130, 1, 10, 20);
        focusTrace.ObserveSwitch(150, 1, 10, 40, 10, 20);
        Require(focusTrace.IsComplete && focusTrace.Switches.Count == 3 &&
            focusTrace.ReadyEvents.Count == 1);
        Require(focusTrace.Switches[0] == new FocusSwitchRecord(90, 0, 0, 20));
        Require(focusTrace.Switches[1] == new FocusSwitchRecord(120, 0, 20, 0));
        Require(focusTrace.Switches[2] == new FocusSwitchRecord(150, 1, 0, 20));
        Require(focusTrace.ReadyEvents[0] == new ReadyEventRecord(130, 1, 20));

        var focusIdentity = new FocusTraceAudit(1, 10, 20, 100, 200);
        focusIdentity.ObserveSwitch(110, 0, 11, 20, 10, 30);
        focusIdentity.ObserveReady(120, 0, 11, 20);
        Require(focusIdentity.IdentityMismatches == 2 && !focusIdentity.IsComplete);

        var focusBounded = new FocusTraceAudit(1, 10, 20, 100, 200, 1);
        focusBounded.ObserveSwitch(110, 0, 10, 30, 10, 20);
        focusBounded.ObserveSwitch(120, 0, 10, 20, 10, 30);
        Require(focusBounded.Switches.Count == 1 && focusBounded.Dropped == 1 &&
            !focusBounded.IsComplete);

        Console.WriteLine("fourteen synthetic structural, lifecycle, focus and DPC/ISR checks PASS");
    }

    private static byte[] Payload(long startQpc, int length)
    {
        var payload = new byte[length];
        BinaryPrimitives.WriteInt64LittleEndian(payload, startQpc);
        return payload;
    }

    private static void Require(bool condition)
    {
        if (!condition)
            throw new InvalidOperationException("scheduler audit self-test failed");
    }
}
