"""Offline test oracle for scheduler occupancy; no ETL or hardware I/O."""

from dataclasses import dataclass


class Unqualified(ValueError):
    """Evidence does not support a complete interval reconstruction."""


@dataclass(frozen=True)
class Switch:
    qpc: int
    cpu: int
    old: int
    new: int


@dataclass(frozen=True)
class Trace:
    clock: int
    frequency: int
    anchor_frequency: int
    lost_events: int
    lost_buffers: int
    cpu_count: int
    same_boot_verified: bool
    switches: tuple[Switch, ...]


@dataclass(frozen=True)
class Lifetime:
    """Externally verified single thread instance, not merely a TID lookup."""

    tid: int
    start: int
    end: int


@dataclass(frozen=True)
class Occupancy:
    scheduled_ticks: int
    not_scheduled_ticks: int
    scheduled_intervals: tuple[tuple[int, int], ...]


def quantify(trace: Trace, life: Lifetime, start: int, end: int) -> Occupancy:
    """Conservative whole-window CPU scheduling partition in integer QPC ticks.

    Reject incomplete per-CPU chains; never fill gaps with guessed idle time.
    Scheduling occupancy is not execution time (e.g. DPC/ISR may intervene).
    A valid result still depends on externally verified provenance and lifetime.
    """
    if (
        trace.clock != 1
        or trace.frequency <= 0
        or trace.frequency != trace.anchor_frequency
        or trace.same_boot_verified is not True
    ):
        raise Unqualified("clock domain not qualified")
    if trace.lost_events != 0 or trace.lost_buffers != 0:
        raise Unqualified("trace loss unknown or nonzero")
    if not (life.tid > 0 and 0 < life.start <= start < end <= life.end):
        raise Unqualified("window outside a verified thread lifetime")
    if trace.cpu_count <= 0:
        raise Unqualified("CPU topology unknown")

    by_cpu: dict[int, list[Switch]] = {}
    for event in trace.switches:
        if not (0 <= event.cpu < trace.cpu_count and event.qpc > 0 and event.old >= 0 and event.new >= 0):
            raise Unqualified("invalid switch fields")
        by_cpu.setdefault(event.cpu, []).append(event)
    if len(by_cpu) != trace.cpu_count:
        raise Unqualified("CPU coverage incomplete")

    intervals: list[tuple[int, int]] = []
    for events in by_cpu.values():
        if events[0].qpc > start or events[-1].qpc < end:
            raise Unqualified("window not bracketed on every CPU")
        for previous, current in zip(events, events[1:]):
            if current.qpc < previous.qpc or current.old != previous.new:
                raise Unqualified("CPU switch chain inconsistent")
            lo, hi = max(start, previous.qpc), min(end, current.qpc)
            if lo < hi and previous.new == life.tid:
                intervals.append((lo, hi))

    intervals.sort()
    for (_, prior_end), (next_start, _) in zip(intervals, intervals[1:]):
        if next_start < prior_end:
            raise Unqualified("target scheduled simultaneously on multiple CPUs")
    ticks = sum(hi - lo for lo, hi in intervals)
    return Occupancy(ticks, end - start - ticks, tuple(intervals))


@dataclass(frozen=True)
class SpanWindow:
    """QPC uncertainty bounds for one Instant-relative IOCTL call span."""

    name: str
    start_min: int
    start_max: int
    end_min: int
    end_max: int
    duration_min: int | None = None
    duration_max: int | None = None


@dataclass(frozen=True)
class FocusSwitch:
    qpc: int
    cpu: int
    old: int
    new: int


@dataclass(frozen=True)
class ReadyEvent:
    qpc: int
    cpu: int
    tid: int


@dataclass(frozen=True)
class KernelInterval:
    kind: str
    cpu: int
    start: int
    end: int


@dataclass(frozen=True)
class KernelOverlap:
    kind: str
    cpu: int
    possible_ticks: int
    guaranteed_ticks: int
    focus_run_possible_ticks: int
    focus_run_guaranteed_ticks: int


@dataclass(frozen=True)
class SpanCorrelation:
    scheduled_ticks_min: int
    scheduled_ticks_max: int
    off_cpu_ticks_min: int
    off_cpu_ticks_max: int
    dpc_isr_preempted_ticks_min: int
    dpc_isr_preempted_ticks_max: int
    scheduled_unattributed_ticks_min: int
    scheduled_unattributed_ticks_max: int
    scheduled_intervals: tuple[tuple[int, int, int], ...]
    ready_wait_ticks: tuple[int, ...]
    kernel_overlaps: tuple[KernelOverlap, ...]


def _overlap(start: int, end: int, lo: int, hi: int) -> int:
    return max(0, min(end, hi) - max(start, lo))


def _union_ticks(intervals: list[tuple[int, int]]) -> int:
    if not intervals:
        return 0
    ordered = sorted(intervals)
    total = 0
    start, end = ordered[0]
    for next_start, next_end in ordered[1:]:
        if next_start > end:
            total += end - start
            start, end = next_start, next_end
        else:
            end = max(end, next_end)
    return total + end - start


def _preempted_ticks(
    run_intervals: list[tuple[int, int, int]],
    kernel: tuple[KernelInterval, ...],
    lo: int,
    hi: int,
) -> int:
    by_cpu: dict[int, list[tuple[int, int]]] = {}
    for event in kernel:
        by_cpu.setdefault(event.cpu, []).append((event.start, event.end))
    intersections: list[tuple[int, int]] = []
    for run_start, run_end, cpu in run_intervals:
        for event_start, event_end in by_cpu.get(cpu, ()):
            start = max(run_start, event_start, lo)
            end = min(run_end, event_end, hi)
            if start < end:
                intersections.append((start, end))
    return _union_ticks(intersections)


def analyze_span(
    span: SpanWindow,
    *,
    tid: int,
    cpu_count: int,
    switches: tuple[FocusSwitch, ...],
    ready: tuple[ReadyEvent, ...],
    kernel: tuple[KernelInterval, ...],
) -> SpanCorrelation:
    """Correlate one Instant-relative call with CPU scheduling and DPC/ISR.

    The span has conservative QPC bounds because Instant's origin is bracketed
    by two QueryPerformanceCounter reads. "Possible" overlaps use the outer
    window; "guaranteed" overlaps use its inner window. CPU scheduled time is
    not instruction-execution time: DPC/ISR can preempt a scheduled thread.
    The scheduled remainder not covered by observed DPC/ISR intervals is
    unattributed time, not proof that the thread executed instructions.
    """
    if tid <= 0 or cpu_count <= 0:
        raise Unqualified("invalid focus identity or CPU topology")
    if not (span.name and 0 < span.start_min <= span.start_max <= span.end_min <= span.end_max):
        raise Unqualified("span is not bracketed by anchor uncertainty")

    current: tuple[int, int] | None = None
    run_intervals: list[tuple[int, int, int]] = []
    last_qpc = 0
    switch_ins: list[int] = []
    for event in switches:
        if (
            event.qpc <= 0
            or event.qpc < last_qpc
            or not 0 <= event.cpu < cpu_count
            or event.old < 0
            or event.new < 0
            or (event.old != tid and event.new != tid)
        ):
            raise Unqualified("invalid or unordered focus switch")
        last_qpc = event.qpc
        if event.old == tid and event.new == tid:
            raise Unqualified("ambiguous self-switch")
        if event.new == tid:
            if current is not None:
                raise Unqualified("focus thread switched in twice")
            current = (event.qpc, event.cpu)
            switch_ins.append(event.qpc)
        if event.old == tid:
            if current is None:
                raise Unqualified("focus thread switched out without switch-in")
            start, cpu = current
            if cpu != event.cpu or event.qpc < start:
                raise Unqualified("focus thread switch-out CPU/time mismatch")
            run_intervals.append((start, event.qpc, cpu))
            current = None
    if current is not None:
        raise Unqualified("focus thread lifetime is not bracketed by switches")

    outer = (span.start_min, span.end_max)
    inner = (span.start_max, span.end_min)
    clipped = tuple(
        (max(start, outer[0]), min(end, outer[1]), cpu)
        for start, end, cpu in run_intervals
        if _overlap(start, end, *outer) > 0
    )
    scheduled_min = sum(_overlap(start, end, *inner) for start, end, _ in run_intervals)
    scheduled_max = sum(_overlap(start, end, *outer) for start, end, _ in run_intervals)
    duration_min = inner[1] - inner[0]
    duration_max = outer[1] - outer[0]
    if (span.duration_min is None) != (span.duration_max is None):
        raise Unqualified("incomplete independent duration bounds")
    if span.duration_min is not None and span.duration_max is not None:
        if not duration_min <= span.duration_min <= span.duration_max <= duration_max:
            raise Unqualified("inconsistent independent duration bounds")
        duration_min, duration_max = span.duration_min, span.duration_max
    scheduled_max = min(scheduled_max, duration_max)
    off_cpu_min = max(0, duration_min - scheduled_max)
    off_cpu_max = max(0, duration_max - scheduled_min)

    ready_waits: list[int] = []
    paired_switch_ins: set[int] = set()
    last_ready = 0
    for event in ready:
        if event.qpc <= 0 or event.qpc < last_ready or not 0 <= event.cpu < cpu_count or event.tid != tid:
            raise Unqualified("invalid or unordered focus ready event")
        last_ready = event.qpc
        if outer[0] <= event.qpc <= outer[1]:
            if any(start <= event.qpc < end for start, end, _ in run_intervals):
                raise Unqualified("ready event occurred while focus thread was running")
            prior_outs = [end for _, end, _ in run_intervals if end <= event.qpc]
            if not prior_outs:
                raise Unqualified("ready event has no preceding focus switch-out")
            next_in = next((qpc for qpc in switch_ins if qpc >= event.qpc), None)
            if next_in is None:
                raise Unqualified("ready event has no subsequent switch-in")
            if next_in in paired_switch_ins:
                raise Unqualified("multiple ready events map to one switch-in")
            paired_switch_ins.add(next_in)
            ready_waits.append(next_in - event.qpc)

    kernel_overlaps: list[KernelOverlap] = []
    for event in kernel:
        if (
            event.kind not in {"DPC", "ThreadedDPC", "TimerDPC", "ISR"}
            or event.start <= 0
            or event.end < event.start
            or not 0 <= event.cpu < cpu_count
        ):
            raise Unqualified("invalid kernel interval")
        possible = _overlap(event.start, event.end, *outer)
        if possible == 0:
            continue
        guaranteed = _overlap(event.start, event.end, *inner)
        focus_possible = sum(
            _overlap(
                max(event.start, run_start),
                min(event.end, run_end),
                *outer,
            )
            for run_start, run_end, cpu in run_intervals
            if cpu == event.cpu and min(event.end, run_end) > max(event.start, run_start)
        )
        focus_guaranteed = sum(
            _overlap(
                max(event.start, run_start),
                min(event.end, run_end),
                *inner,
            )
            for run_start, run_end, cpu in run_intervals
            if cpu == event.cpu and min(event.end, run_end) > max(event.start, run_start)
        )
        kernel_overlaps.append(
            KernelOverlap(
                event.kind,
                event.cpu,
                possible,
                guaranteed,
                focus_possible,
                focus_guaranteed,
            )
        )

    preempted_min = _preempted_ticks(run_intervals, kernel, *inner)
    preempted_max = min(scheduled_max, _preempted_ticks(run_intervals, kernel, *outer))
    return SpanCorrelation(
        scheduled_min,
        scheduled_max,
        off_cpu_min,
        off_cpu_max,
        preempted_min,
        preempted_max,
        max(0, scheduled_min - preempted_max),
        max(0, scheduled_max - preempted_min),
        clipped,
        tuple(ready_waits),
        tuple(kernel_overlaps),
    )
