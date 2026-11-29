"""Bounded, contiguous packet-to-block assembly; no OS or audio dependencies."""


class Blocks:
    def __init__(self, seconds, emit):
        if not 1 <= seconds <= 30:
            raise ValueError("invalid block duration")
        self.seconds = seconds
        self.emit = emit
        self.rate = None
        self.expected = None
        self.prev_pos = None
        self.prev_qpc = None
        self.first_pos = None
        self.first_qpc_ns = None
        self.data = []

    @property
    def pending(self):
        return len(self.data)

    def feed(self, samples, rate, pos, qpc, flags):
        if not 32000 <= rate <= 192000 or not 0 < len(samples) <= rate or qpc <= 0 or flags & 5:
            raise ValueError("invalid stream packet")
        if self.rate is not None and (
            rate != self.rate
            or pos != self.expected
            or qpc < self.prev_qpc
            or abs((qpc - self.prev_qpc) * 100 - (pos - self.prev_pos) * 1e9 / rate) > 5_000_000
        ):
            raise ValueError("discontinuous stream packet")
        self.rate = rate
        self.expected = pos + len(samples)
        self.prev_pos, self.prev_qpc = pos, qpc
        offset = 0
        while offset < len(samples):
            stamp = qpc * 100 + offset * 1_000_000_000 // rate
            if not self.data:
                self.first_pos = pos + offset
                self.first_qpc_ns = stamp
            elif abs(stamp - self.first_qpc_ns - (pos + offset - self.first_pos) * 1e9 / rate) > 5_000_000:
                raise ValueError("discontinuous block clock")
            take = min(rate * self.seconds - len(self.data), len(samples) - offset)
            self.data.extend(samples[offset : offset + take])
            offset += take
            if len(self.data) == rate * self.seconds:
                block, self.data = self.data, []
                self.emit(block, rate, self.first_qpc_ns)


def window_starts(rate, size, hop):
    """Cover the last sample too, without zero padding or a hole at each second."""
    if not 0 < hop <= size <= rate:
        raise ValueError("invalid FFT geometry")
    starts = list(range(0, rate - size + 1, hop))
    if starts[-1] != rate - size:
        starts.append(rate - size)
    return starts


def check_anchor(a, b, first_qpc_ns, seconds, rate):
    elapsed = b["qpc_ns"] - a["qpc_ns"]
    if (
        elapsed <= 0
        or abs(b["utc_ns"] - a["utc_ns"] - elapsed) > 20_000_000
        or abs((b["tick_ms"] - a["tick_ms"]) * 1_000_000 - elapsed) > 32_000_000
    ):
        raise ValueError("clock discontinuity")
    end = first_qpc_ns + (seconds * rate) * 1_000_000_000 // rate
    if first_qpc_ns < a["qpc_ns"] - 200_000_000 or end > b["qpc_ns"] + 20_000_000:
        raise ValueError("block outside capture clock")
