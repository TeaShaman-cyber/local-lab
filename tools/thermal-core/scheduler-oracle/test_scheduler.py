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
