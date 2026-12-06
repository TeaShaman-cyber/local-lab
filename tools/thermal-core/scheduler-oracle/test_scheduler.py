import unittest

from scheduler import Lifetime, Switch, Trace, Unqualified, quantify


def fixture(events=None, **changes):
    # TID 7 runs on CPU 0 for [100,130), then CPU 1 for [140,160).
    base = dict(
        clock=1,
        frequency=10_000_000,
        anchor_frequency=10_000_000,
        lost_events=0,
        lost_buffers=0,
        cpu_count=2,
        same_boot_verified=True,
        switches=tuple(
            events
            if events is not None
            else [
                Switch(90, 0, 11, 12),
                Switch(90, 1, 21, 22),
                Switch(100, 0, 12, 7),
                Switch(130, 0, 7, 12),
                Switch(140, 1, 22, 7),
                Switch(160, 1, 7, 22),
                Switch(180, 0, 12, 11),
                Switch(180, 1, 22, 21),
            ]
        ),
    )
    base.update(changes)
    return Trace(**base)


class QualificationTests(unittest.TestCase):
    def run_case(self, trace, start=100, end=170, life=Lifetime(7, 80, 190)):
        return quantify(trace, life, start, end)

    def test_migration_and_off_cpu(self):
        result = self.run_case(fixture())
        self.assertEqual((result.scheduled_ticks, result.not_scheduled_ticks), (50, 20))
        self.assertEqual(result.scheduled_intervals, ((100, 130), (140, 160)))

    def test_clips_intervals_to_window(self):
        result = self.run_case(fixture(), 110, 150)
        self.assertEqual((result.scheduled_ticks, result.not_scheduled_ticks), (30, 10))

    def test_rejects_unverified_boot(self):
        with self.assertRaises(Unqualified):
            self.run_case(fixture(same_boot_verified=False))

    def test_rejects_non_qpc_clock(self):
        with self.assertRaises(Unqualified):
            self.run_case(fixture(clock=2))

    def test_rejects_wrong_frequency(self):
        with self.assertRaises(Unqualified):
            self.run_case(fixture(frequency=1))

    def test_rejects_reported_loss(self):
        for field in ("lost_events", "lost_buffers"):
            with self.subTest(field=field), self.assertRaises(Unqualified):
                self.run_case(fixture(**{field: 1}))

    def test_rejects_unknown_loss(self):
        with self.assertRaises(Unqualified):
            self.run_case(fixture(lost_buffers=None))

    def test_rejects_invalid_cpu(self):
        events = list(fixture().switches) + [Switch(190, 2, 0, 1)]
        with self.assertRaises(Unqualified):
            self.run_case(fixture(events))

    def test_non_target_stays_unscheduled(self):
        result = self.run_case(fixture(), life=Lifetime(999, 80, 190))
        self.assertEqual((result.scheduled_ticks, result.not_scheduled_ticks), (0, 70))

    def test_rejects_unknown_lifetime(self):
        with self.assertRaises(Unqualified):
            self.run_case(fixture(), life=Lifetime(7, 120, 190))

    def test_rejects_uncovered_cpu(self):
        with self.assertRaises(Unqualified):
            self.run_case(fixture(cpu_count=3))

    def test_rejects_unbracketed_window(self):
        with self.assertRaises(Unqualified):
            self.run_case(fixture(), 100, 181)

    def test_rejects_broken_chain(self):
        events = list(fixture().switches)
        events[3] = Switch(130, 0, 99, 12)
        with self.assertRaises(Unqualified):
            self.run_case(fixture(events))

    def test_rejects_backward_cpu_clock(self):
        events = list(fixture().switches)
        events[2], events[3] = events[3], events[2]
        with self.assertRaises(Unqualified):
            self.run_case(fixture(events))

    def test_rejects_overlapping_target_execution(self):
        events = list(fixture().switches)
        events[4] = Switch(120, 1, 22, 7)
        with self.assertRaises(Unqualified):
            self.run_case(fixture(events))

    def test_accepts_touching_intervals_on_migration(self):
        events = list(fixture().switches)
        events[4] = Switch(130, 1, 22, 7)
        result = self.run_case(fixture(events))
        self.assertEqual(result.scheduled_ticks, 60)

    def test_rejects_idle_thread_as_target(self):
        with self.assertRaises(Unqualified):
            self.run_case(fixture(), life=Lifetime(0, 80, 190))

    def test_zero_duration_switches_on_same_cpu(self):
        events = list(fixture().switches)
        events.insert(3, Switch(100, 0, 7, 31))
        events.insert(4, Switch(100, 0, 31, 7))
        self.assertEqual(self.run_case(fixture(events)).scheduled_ticks, 50)


if __name__ == "__main__":
    unittest.main()


class SpanCorrelationTests(unittest.TestCase):
    def test_migrating_thread_has_bounded_scheduled_and_off_cpu_time(self):
        from scheduler import FocusSwitch, SpanWindow, analyze_span

        result = analyze_span(
            SpanWindow("address", 100, 102, 148, 150),
            tid=7,
            cpu_count=2,
            switches=(
                FocusSwitch(90, 0, 11, 7),
                FocusSwitch(120, 0, 7, 12),
                FocusSwitch(130, 1, 21, 7),
                FocusSwitch(160, 1, 7, 22),
            ),
            ready=(),
            kernel=(),
        )
        self.assertEqual((result.scheduled_ticks_min, result.scheduled_ticks_max), (36, 40))
        self.assertEqual((result.off_cpu_ticks_min, result.off_cpu_ticks_max), (6, 14))
        self.assertEqual(result.scheduled_intervals, ((100, 120, 0), (130, 150, 1)))

    def test_ready_to_run_delay_is_paired_with_next_switch_in(self):
        from scheduler import FocusSwitch, ReadyEvent, SpanWindow, analyze_span

        result = analyze_span(
            SpanWindow("status", 100, 100, 150, 150),
            tid=7,
            cpu_count=1,
            switches=(
                FocusSwitch(90, 0, 11, 7),
                FocusSwitch(120, 0, 7, 12),
                FocusSwitch(130, 0, 12, 7),
                FocusSwitch(160, 0, 7, 11),
            ),
            ready=(ReadyEvent(124, 0, 7),),
            kernel=(),
        )
        self.assertEqual(result.ready_wait_ticks, (6,))

    def test_kernel_intervals_distinguish_focus_cpu_execution(self):
        from scheduler import FocusSwitch, KernelInterval, SpanWindow, analyze_span

        result = analyze_span(
            SpanWindow("address", 100, 100, 150, 150),
            tid=7,
            cpu_count=2,
            switches=(
                FocusSwitch(90, 0, 11, 7),
                FocusSwitch(120, 0, 7, 12),
                FocusSwitch(130, 1, 21, 7),
                FocusSwitch(160, 1, 7, 22),
            ),
            ready=(),
            kernel=(
                KernelInterval("DPC", 0, 110, 115),
                KernelInterval("ISR", 0, 125, 128),
                KernelInterval("TimerDPC", 1, 132, 135),
                KernelInterval("DPC", 1, 149, 151),
            ),
        )
        self.assertEqual(
            [(item.kind, item.possible_ticks, item.focus_run_possible_ticks) for item in result.kernel_overlaps],
            [("DPC", 5, 5), ("ISR", 3, 0), ("TimerDPC", 3, 3), ("DPC", 1, 1)],
        )

    def test_rejects_unclosed_focus_interval(self):
        from scheduler import FocusSwitch, SpanWindow, Unqualified, analyze_span

        with self.assertRaises(Unqualified):
            analyze_span(
                SpanWindow("address", 100, 100, 150, 150),
                tid=7,
                cpu_count=1,
                switches=(FocusSwitch(90, 0, 11, 7),),
                ready=(),
                kernel=(),
            )

    def test_rejects_duplicate_switch_in(self):
        from scheduler import FocusSwitch, SpanWindow, Unqualified, analyze_span

        with self.assertRaises(Unqualified):
            analyze_span(
                SpanWindow("address", 100, 100, 150, 150),
                tid=7,
                cpu_count=2,
                switches=(
                    FocusSwitch(90, 0, 11, 7),
                    FocusSwitch(95, 1, 21, 7),
                    FocusSwitch(160, 1, 7, 22),
                ),
                ready=(),
                kernel=(),
            )

    def test_rejects_span_shorter_than_anchor_uncertainty(self):
        from scheduler import FocusSwitch, SpanWindow, Unqualified, analyze_span

        with self.assertRaises(Unqualified):
            analyze_span(
                SpanWindow("tiny", 100, 110, 108, 120),
                tid=7,
                cpu_count=1,
                switches=(
                    FocusSwitch(90, 0, 11, 7),
                    FocusSwitch(130, 0, 7, 11),
                ),
                ready=(),
                kernel=(),
            )

    def test_rejects_ready_event_without_switch_in(self):
        from scheduler import FocusSwitch, ReadyEvent, SpanWindow, Unqualified, analyze_span

        with self.assertRaises(Unqualified):
            analyze_span(
                SpanWindow("status", 100, 100, 150, 150),
                tid=7,
                cpu_count=1,
                switches=(
                    FocusSwitch(90, 0, 11, 7),
                    FocusSwitch(120, 0, 7, 11),
                ),
                ready=(ReadyEvent(124, 0, 7),),
                kernel=(),
            )

    def test_rejects_invalid_kernel_interval(self):
        from scheduler import FocusSwitch, KernelInterval, SpanWindow, Unqualified, analyze_span

        with self.assertRaises(Unqualified):
            analyze_span(
                SpanWindow("address", 100, 100, 150, 150),
                tid=7,
                cpu_count=1,
                switches=(
                    FocusSwitch(90, 0, 11, 7),
                    FocusSwitch(160, 0, 7, 11),
                ),
                ready=(),
                kernel=(KernelInterval("DPC", 1, 110, 115),),
            )


class SpanCorrelationHardeningTests(unittest.TestCase):
    def test_ready_event_while_focus_thread_is_running_is_rejected(self):
        from scheduler import FocusSwitch, ReadyEvent, SpanWindow, Unqualified, analyze_span

        with self.assertRaises(Unqualified):
            analyze_span(
                SpanWindow("running", 100, 100, 150, 150),
                tid=7,
                cpu_count=1,
                switches=(
                    FocusSwitch(90, 0, 11, 7),
                    FocusSwitch(120, 0, 7, 12),
                    FocusSwitch(160, 0, 12, 7),
                    FocusSwitch(180, 0, 7, 11),
                ),
                ready=(ReadyEvent(110, 0, 7),),
                kernel=(),
            )

    def test_two_ready_events_cannot_reuse_one_switch_in(self):
        from scheduler import FocusSwitch, ReadyEvent, SpanWindow, Unqualified, analyze_span

        with self.assertRaises(Unqualified):
            analyze_span(
                SpanWindow("duplicate-ready", 100, 100, 150, 150),
                tid=7,
                cpu_count=1,
                switches=(
                    FocusSwitch(90, 0, 11, 7),
                    FocusSwitch(120, 0, 7, 12),
                    FocusSwitch(160, 0, 12, 7),
                    FocusSwitch(180, 0, 7, 11),
                ),
                ready=(
                    ReadyEvent(124, 0, 7),
                    ReadyEvent(126, 0, 7),
                ),
                kernel=(),
            )

    def test_dpc_and_isr_union_is_not_double_counted(self):
        from scheduler import FocusSwitch, KernelInterval, SpanWindow, analyze_span

        result = analyze_span(
            SpanWindow("nested-kernel", 100, 100, 150, 150),
            tid=7,
            cpu_count=1,
            switches=(
                FocusSwitch(90, 0, 11, 7),
                FocusSwitch(160, 0, 7, 11),
            ),
            ready=(),
            kernel=(
                KernelInterval("DPC", 0, 110, 115),
                KernelInterval("ISR", 0, 112, 118),
                KernelInterval("TimerDPC", 0, 116, 119),
            ),
        )
        self.assertEqual((result.dpc_isr_preempted_ticks_min, result.dpc_isr_preempted_ticks_max), (9, 9))
        self.assertEqual(
            (result.scheduled_unattributed_ticks_min, result.scheduled_unattributed_ticks_max),
            (41, 41),
        )

    def test_kernel_preemption_respects_anchor_uncertainty(self):
        from scheduler import FocusSwitch, KernelInterval, SpanWindow, analyze_span

        result = analyze_span(
            SpanWindow("uncertain-boundaries", 100, 105, 145, 150),
            tid=7,
            cpu_count=2,
            switches=(
                FocusSwitch(90, 0, 11, 7),
                FocusSwitch(120, 0, 7, 12),
                FocusSwitch(130, 1, 21, 7),
                FocusSwitch(160, 1, 7, 22),
            ),
            ready=(),
            kernel=(KernelInterval("DPC", 0, 102, 108),),
        )
        self.assertEqual((result.dpc_isr_preempted_ticks_min, result.dpc_isr_preempted_ticks_max), (3, 6))
        self.assertEqual(
            (result.scheduled_unattributed_ticks_min, result.scheduled_unattributed_ticks_max),
            (24, 37),
        )

    def test_dpc_on_another_cpu_does_not_preempt_focus_run(self):
        from scheduler import FocusSwitch, KernelInterval, SpanWindow, analyze_span

        result = analyze_span(
            SpanWindow("other-cpu", 100, 100, 150, 150),
            tid=7,
            cpu_count=2,
            switches=(
                FocusSwitch(90, 0, 11, 7),
                FocusSwitch(160, 0, 7, 11),
            ),
            ready=(),
            kernel=(KernelInterval("DPC", 1, 110, 140),),
        )
        self.assertEqual((result.dpc_isr_preempted_ticks_min, result.dpc_isr_preempted_ticks_max), (0, 0))
        self.assertEqual(
            (result.scheduled_unattributed_ticks_min, result.scheduled_unattributed_ticks_max),
            (50, 50),
        )


class SharedAnchorUncertaintyTests(unittest.TestCase):
    def test_common_anchor_does_not_inflate_call_duration_bounds(self):
        from scheduler import FocusSwitch, SpanWindow, analyze_span

        result = analyze_span(
            SpanWindow("fixed-duration", 100, 110, 200, 210, 100, 100),
            tid=7,
            cpu_count=1,
            switches=(
                FocusSwitch(90, 0, 11, 7),
                FocusSwitch(220, 0, 7, 11),
            ),
            ready=(),
            kernel=(),
        )
        self.assertEqual((result.scheduled_ticks_min, result.scheduled_ticks_max), (90, 100))
        self.assertEqual((result.off_cpu_ticks_min, result.off_cpu_ticks_max), (0, 10))
