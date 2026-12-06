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
    if (trace.clock != 1 or trace.frequency <= 0 or
            trace.frequency != trace.anchor_frequency or
            trace.same_boot_verified is not True):
        raise Unqualified('clock domain not qualified')
    if trace.lost_events != 0 or trace.lost_buffers != 0:
        raise Unqualified('trace loss unknown or nonzero')
    if not (life.tid > 0 and 0 < life.start <= start < end <= life.end):
        raise Unqualified('window outside a verified thread lifetime')
    if trace.cpu_count <= 0:
        raise Unqualified('CPU topology unknown')

    by_cpu: dict[int, list[Switch]] = {}
    for event in trace.switches:
        if not (0 <= event.cpu < trace.cpu_count and event.qpc > 0 and
                event.old >= 0 and event.new >= 0):
            raise Unqualified('invalid switch fields')
        by_cpu.setdefault(event.cpu, []).append(event)
    if len(by_cpu) != trace.cpu_count:
        raise Unqualified('CPU coverage incomplete')

    intervals: list[tuple[int, int]] = []
    for events in by_cpu.values():
        if events[0].qpc > start or events[-1].qpc < end:
            raise Unqualified('window not bracketed on every CPU')
        for previous, current in zip(events, events[1:]):
            if current.qpc < previous.qpc or current.old != previous.new:
                raise Unqualified('CPU switch chain inconsistent')
            lo, hi = max(start, previous.qpc), min(end, current.qpc)
            if lo < hi and previous.new == life.tid:
                intervals.append((lo, hi))

    intervals.sort()
    for (_, prior_end), (next_start, _) in zip(intervals, intervals[1:]):
        if next_start < prior_end:
            raise Unqualified('target scheduled simultaneously on multiple CPUs')
    ticks = sum(hi - lo for lo, hi in intervals)
    return Occupancy(ticks, end - start - ticks, tuple(intervals))
