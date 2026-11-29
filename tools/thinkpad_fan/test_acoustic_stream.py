"""Synthetic packet stream; no actual microphone in tests."""

import pytest
from acoustic_stream import Blocks

RATE = 48000


def packet(pos, count=480, flags=0):
    return [0.0] * count, RATE, pos, 10000000 + pos * 10000000 // RATE, flags


def test_exact_blocks_and_packet_boundary_continuity():
    blocks = []
    b = Blocks(1, lambda *args: blocks.append(args))
    # Packets intentionally not aligned to seconds.
    for pos in range(0, 100000, 1000):
        b.feed(*packet(pos, 1000))
    assert len(blocks) == 2
    assert [len(x[0]) for x in blocks] == [RATE, RATE]
    assert [x[2] for x in blocks] == [1000000000, 2000000000]
    assert b.pending == 4000


def test_gap_is_rejected_without_publishing_partial_block():
    blocks = []
    b = Blocks(1, lambda *args: blocks.append(args))
    b.feed(*packet(0))
    with pytest.raises(ValueError, match="discontinuous"):
        b.feed(*packet(960))
    assert not blocks


@pytest.mark.parametrize("flags", [1, 4, 5])
def test_flagged_packet_is_never_published(flags):
    b = Blocks(1, lambda *args: pytest.fail("unexpected publication"))
    with pytest.raises(ValueError):
        b.feed(*packet(0, flags=flags))


def test_rate_change_and_clock_jump_rejected():
    b = Blocks(1, lambda *args: pytest.fail("unexpected publication"))
    b.feed(*packet(0))
    with pytest.raises(ValueError):
        b.feed([0.0] * 480, 44100, 480, 10100000, 0)
    with pytest.raises(ValueError):
        b.feed([0.0] * 480, RATE, 480, 12000000, 0)


def test_completed_block_survives_later_gap():
    blocks = []
    b = Blocks(1, lambda *args: blocks.append(args))
    for pos in range(0, RATE, 480):
        b.feed(*packet(pos))
    with pytest.raises(ValueError):
        b.feed(*packet(RATE + 480))
    assert len(blocks) == 1


def test_fft_covers_every_sample():
    from acoustic_stream import window_starts

    starts = window_starts(48000, 8192, 4096)
    assert starts[0] == 0 and starts[-1] + 8192 == 48000
    assert all(b - a <= 8192 for a, b in zip(starts, starts[1:]))


def test_anchor_drift_and_clock_step():
    from acoustic_stream import check_anchor

    a = {"qpc_ns": 1000000000, "utc_ns": 1700000000000000000, "tick_ms": 1000}
    b = {"qpc_ns": 21000000000, "utc_ns": 1700000020000000000, "tick_ms": 21000}
    check_anchor(a, b, 1000000000, 20, 48000)
    with pytest.raises(ValueError, match="clock discontinuity"):
        check_anchor(a, {**b, "utc_ns": b["utc_ns"] + 1000000000}, 1000000000, 20, 48000)
    with pytest.raises(ValueError, match="outside"):
        check_anchor(a, b, 500000000, 20, 48000)


def test_storage_cap_does_not_open_microphone(tmp_path, monkeypatch):
    import json

    import acoustic_continuous as c
    import acoustic_windows as w
    import hardware_warehouse

    (tmp_path / "acoustic-periodic").mkdir()
    (tmp_path / "acoustic-periodic/endpoint.txt").write_text("pinned")
    monkeypatch.setattr(hardware_warehouse, "check_room", lambda _: None)
    monkeypatch.setattr(c, "CAP", 1)
    monkeypatch.setattr(w, "capture", lambda *a, **k: pytest.fail("microphone opened"))
    c.run(tmp_path, 2**40)
    assert json.loads((tmp_path / "acoustic-high-duty/status.json").read_text())["status"] == "storage_paused"


def test_multiple_blocks_in_one_stream(tmp_path, monkeypatch):
    import acoustic_continuous as c
    import acoustic_windows as w

    (tmp_path / "acoustic-periodic").mkdir()
    (tmp_path / "acoustic-periodic/endpoint.txt").write_text("pinned")
    monkeypatch.setattr(c, "SECONDS", 1)
    monkeypatch.setattr(c, "storage_gate", lambda *a: None)
    starts = []
    writes = []
    times = iter(
        [
            {"qpc_ns": 2_000_000_000, "utc_ns": 2_000_000_000, "tick_ms": 2000},
            {"qpc_ns": 3_000_000_000, "utc_ns": 3_000_000_000, "tick_ms": 3000},
        ]
    )
    monkeypatch.setattr(w, "clock_anchor", lambda: next(times))
    from concurrent.futures import Future

    class SyncExecutor:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def submit(self, fn, *args):
            f = Future()
            f.set_result(fn(*args))
            return f

    monkeypatch.setattr(c, "ThreadPoolExecutor", SyncExecutor)

    def write(root, base, samples, rate, first, before, after, qpc, meta, last):
        writes.append((first, last, len(samples)))
        return first + 1_000_000_000

    monkeypatch.setattr(c, "write_block", write)
    now = [0]
    monkeypatch.setattr(c.time, "time", lambda: now[0])

    def capture(seconds, *, raw, expected_endpoint, stream, stop):
        starts.append(expected_endpoint)
        b = stream({"qpc_ns": 1_000_000_000, "utc_ns": 1_000_000_000, "tick_ms": 1000}, {}, lambda: False)
        for pos in range(0, 96000, 480):
            b.feed(*packet(pos))
        now[0] = 100
        assert stop()

    monkeypatch.setattr(w, "capture", capture)
    c.run(tmp_path, 100)
    assert starts == ["pinned"]
    assert writes == [(1_000_000_000, 0, 48000), (2_000_000_000, 2_000_000_000, 48000)]


def test_interruption_receipt_survives_next_status(tmp_path, monkeypatch):
    import json

    import acoustic_continuous as c
    import acoustic_windows as w

    (tmp_path / "acoustic-periodic").mkdir()
    (tmp_path / "acoustic-periodic/endpoint.txt").write_text("pinned")
    monkeypatch.setattr(c, "storage_gate", lambda *a: None)
    now = [0]
    monkeypatch.setattr(c.time, "time", lambda: now[0])
    monkeypatch.setattr(c.time, "sleep", lambda _: now.__setitem__(0, now[0] + 1))

    def capture(*args, **kwargs):
        if now[0] == 0:
            raise RuntimeError("microphone already in use")
        now[0] = 100

    monkeypatch.setattr(w, "capture", capture)
    c.run(tmp_path, 100)
    base = tmp_path / "acoustic-high-duty"
    assert json.loads((base / "status.json").read_text())["status"] == "expired"
    rows = [json.loads(line) for line in (base / "interruptions.jsonl").read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["reason"] == "microphone_busy"
    assert rows[0]["last_end_ns"] == 0


def test_receipt_is_bounded_and_does_not_store_arbitrary_error_text(tmp_path, monkeypatch):
    import json

    import acoustic_continuous as c

    monkeypatch.setattr(c, "JOURNAL_CAP", 512)
    for i in range(20):
        c.record_interruption(tmp_path, 123, OSError("private path or device name"))
    p = tmp_path / "interruptions.jsonl"
    assert p.stat().st_size <= 512
    rows = [json.loads(line) for line in p.read_text().splitlines()]
    assert rows and all(r["reason"] == "os_error" for r in rows)
    assert "private" not in p.read_text()
    assert not c.record_interruption(tmp_path, 123, ValueError("invalid stream packet"))


@pytest.mark.parametrize("frames,flags,reason", [(0, 0, "invalid_frame_count"), (480, 1, "invalid_packet")])
def test_enriched_capture_packet_reason(tmp_path, frames, flags, reason):
    import json

    import acoustic_continuous as c
    from acoustic_windows import admit_capture_packet

    with pytest.raises(ValueError) as err:
        admit_capture_packet(frames, flags, 48000, 480, 2, 1000, 10000000, 960, 5)
    assert c.record_interruption(tmp_path, 0, err.value)
    row = json.loads((tmp_path / "interruptions.jsonl").read_text())
    assert row["reason"] == reason
    assert "flags=" not in str(row)


@pytest.mark.parametrize("writer_fails", [False, True])
def test_capture_failure_receipt_precedes_pending_writer(tmp_path, monkeypatch, writer_fails):
    import json

    import acoustic_continuous as c
    import acoustic_windows as w

    (tmp_path / "acoustic-periodic").mkdir()
    (tmp_path / "acoustic-periodic/endpoint.txt").write_text("pinned")
    monkeypatch.setattr(c, "SECONDS", 1)
    monkeypatch.setattr(c, "storage_gate", lambda *a: None)
    now = [10]
    monkeypatch.setattr(c.time, "time", lambda: now[0])
    monkeypatch.setattr(c.time, "time_ns", lambda: now[0] * 10**9)
    monkeypatch.setattr(c.time, "sleep", lambda _: now.__setitem__(0, 100))
    anchor = {"qpc_ns": 1000000000, "utc_ns": 1000000000, "tick_ms": 1000}
    monkeypatch.setattr(w, "clock_anchor", lambda: {"qpc_ns": 2000000000, "utc_ns": 2000000000, "tick_ms": 2000})

    class Pending:
        def done(self):
            return False

        def result(self):
            now[0] = 15
            if writer_fails:
                raise c.StoragePaused("storage cap")
            return 2000000000

    class Executor:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def submit(self, *args):
            return Pending()

    monkeypatch.setattr(c, "ThreadPoolExecutor", Executor)

    def capture(*args, stream, **kwargs):
        b = stream(anchor, {}, lambda: False)
        for pos in range(0, RATE, 480):
            b.feed(*packet(pos))
        raise RuntimeError("another capture session started; discarded")

    monkeypatch.setattr(w, "capture", capture)
    c.run(tmp_path, 100)
    rows = [json.loads(line) for line in (tmp_path / "acoustic-high-duty/interruptions.jsonl").read_text().splitlines()]
    assert rows[0]["reason"] == "microphone_contention"
    assert rows[0]["utc_ns"] == 10 * 10**9
    assert len(rows) == (2 if writer_fails else 1)
    if writer_fails:
        assert rows[1]["reason"] == "storage_paused"
