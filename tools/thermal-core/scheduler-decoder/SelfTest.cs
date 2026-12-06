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
        Require(focus.ProcessEvents.Count == 2 && focus.ThreadEvents.Count == 2);

        var incomplete = new FocusLifecycle(10, 20);
        incomplete.ObserveProcess("ProcessStart", 10, 90);
        incomplete.ObserveThread("ThreadStart", 10, 20, 95);
        incomplete.ObserveProcess("ProcessStop", 10, 110);
        Require(incomplete.ProcessBracketed && !incomplete.ThreadBracketed);
        Require(!incomplete.AnchorBracketed(100, 102));

        Console.WriteLine("eight synthetic audit cases PASS");
    }

    private static void Require(bool condition)
    {
        if (!condition)
            throw new InvalidOperationException("scheduler audit self-test failed");
    }
}
