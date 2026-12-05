"""Continuous local WASAPI diagnostic features; no retained PCM or network."""

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from acoustic_stream import Blocks, check_anchor

SECONDS = 20
CAP = 128 * 1024**2
JOURNAL_CAP = 2 * 1024**2

# Record only known diagnostic categories; arbitrary exception text may include
# local paths or endpoint names. No PCM, endpoint identity or transcript.
REASONS = {
    "microphone already in use": "microphone_busy",
    "another capture session started; discarded": "microphone_contention",
    "capture contention; discarded": "microphone_contention",
    "capture endpoint changed": "endpoint_changed",
    "capture endpoint inactive": "endpoint_inactive",
    "invalid stream packet": "invalid_packet",
    "discontinuous stream packet": "packet_discontinuity",
    "discontinuous block clock": "packet_clock_discontinuity",
    "clock discontinuity": "clock_discontinuity",
    "clock anchor too wide": "clock_anchor_uncertain",
    "block outside capture clock": "block_clock_bounds",
    "overlapping block clock": "block_overlap",
    "analysis backlog; stream interrupted": "analysis_backlog",
    "unsupported format": "unsupported_format",
    "unexpected capture buffer size": "buffer_size",
}


def record_interruption(base, last, exc):
    reason = REASONS.get(str(exc))
    if isinstance(exc, ValueError):
        # admit_capture_packet adds diagnostic fields after this delimiter.
        prefix, marker, _ = str(exc).partition("; flags=")
        if marker:
            reason = {
                "invalid audio frame count": "invalid_frame_count",
                "invalid audio packet after startup": "invalid_packet",
            }.get(prefix, reason)
    if isinstance(exc, StoragePaused):
        reason = "storage_paused"
    if reason is None:
        reason = "os_error" if isinstance(exc, OSError) else "other_error"
    row = {"schema": 1, "utc_ns": time.time_ns(), "last_end_ns": last, "reason": reason}
    # A WASAPI HRESULT is useful and does not contain device/user identifiers.
    msg = str(exc)
    if isinstance(exc, OSError) and len(msg) == 10 and msg.startswith("0x"):
        try:
            row["hresult"] = int(msg, 16)
        except ValueError:
            pass
    raw = (json.dumps(row, separators=(",", ":")) + "\n").encode()
    path = base / "interruptions.jsonl"
    try:
        size = path.stat().st_size if path.exists() else 0
        if size + len(raw) > JOURNAL_CAP:
            return False
        with path.open("ab") as f:
            f.write(raw)
        return True
    except OSError:
        return False


def previous_end(folder):
    paths = sorted(folder.glob("trace-*.json"))
    if not paths:
        return 0
    r = json.loads(paths[-1].read_text(encoding="utf-8"))
    return r["first_utc_ns"] + round(r["sample_count"] * 1e9 / r["sample_rate"])


class StoragePaused(RuntimeError):
    pass


def storage_gate(root, base):
    from hardware_warehouse import check_room

    try:
        check_room(root)
    except RuntimeError as exc:
        raise StoragePaused(str(exc)) from exc
    if sum(p.stat().st_size for p in base.glob("trace-*.json")) + 65536 > CAP:
        raise StoragePaused("acoustic storage cap; paused")


def write_block(root, base, samples, rate, first, before, after, qpc, metadata, last):
    from acoustic_high_duty import features
    from acoustic_periodic import atomic_json

    storage_gate(root, base)
    result = features(samples, rate, first, cover_tail=True, rotor_peaks=True)
    result["gap_ns"] = first - last if last else None
    result["clock"] = {"before": before, "after": after, "first_qpc_ns": qpc}
    result["capture_quality"] = {**metadata, "continuous": True, "fft_tail_covered": True}
    dest = base / f"trace-{first}.json"
    if dest.exists():
        raise ValueError("duplicate capture")
    atomic_json(dest, result)
    end = first + round(len(samples) * 1e9 / rate)
    atomic_json(
        base / "status.json", {"status": "streaming", "utc_ns": time.time_ns(), "last_end_ns": end, "trace": dest.name}
    )
    return end


def run(root, expires):
    from acoustic_periodic import atomic_json
    from acoustic_windows import capture, clock_anchor

    base = root / "acoustic-high-duty"
    base.mkdir(exist_ok=True)
    endpoint = (root / "acoustic-periodic/endpoint.txt").read_text().strip()
    last = previous_end(base)
    while time.time() < expires:
        future = None
        recorded_failure = None
        receipt_written = False
        try:
            storage_gate(root, base)
            with ThreadPoolExecutor(max_workers=1) as executor:

                def collect_finished():
                    nonlocal future, last
                    if future is not None and future.done():
                        completed, future = future, None
                        last = completed.result()

                def stop():
                    collect_finished()
                    return time.time() >= expires

                def factory(anchor, metadata, busy):
                    before = anchor

                    def emit(samples, rate, qpc):
                        nonlocal future, before
                        collect_finished()
                        if future is not None:
                            raise RuntimeError("analysis backlog; stream interrupted")
                        if busy():
                            raise RuntimeError("another capture session started; discarded")
                        after = clock_anchor()
                        check_anchor(before, after, qpc, SECONDS, rate)
                        first = before["utc_ns"] + qpc - before["qpc_ns"]
                        if last and first < last - 20_000_000:
                            raise ValueError("overlapping block clock")
                        future = executor.submit(
                            write_block, root, base, samples, rate, first, before, after, qpc, metadata, last
                        )
                        before = after

                    return Blocks(SECONDS, emit)

                atomic_json(
                    base / "status.json", {"status": "opening_stream", "utc_ns": time.time_ns(), "last_end_ns": last}
                )
                try:
                    capture(
                        max(1, expires - time.time()), raw=True, expected_endpoint=endpoint, stream=factory, stop=stop
                    )
                except (RuntimeError, ValueError, OSError) as exc:
                    # Record the observation before waiting on the independent writer.
                    recorded_failure = exc
                    receipt_written = record_interruption(base, last, exc)
                    raise
                finally:
                    # A completed, independently validated block is not lost on a later gap.
                    if future is not None:
                        completed, future = future, None
                        last = completed.result()
        except StoragePaused as exc:
            recorded = receipt_written if exc is recorded_failure else record_interruption(base, last, exc)
            atomic_json(
                base / "status.json",
                {
                    "status": "storage_paused",
                    "receipt_written": recorded,
                    "utc_ns": time.time_ns(),
                    "last_end_ns": last,
                    "reason": str(exc)[:200],
                },
            )
            return
        except (RuntimeError, ValueError, OSError) as exc:
            recorded = receipt_written if exc is recorded_failure else record_interruption(base, last, exc)
            atomic_json(
                base / "status.json",
                {
                    "status": "interrupted",
                    "utc_ns": time.time_ns(),
                    "last_end_ns": last,
                    "reason": str(exc)[:200],
                    "receipt_written": recorded,
                },
            )
            time.sleep(2)
    atomic_json(base / "status.json", {"status": "expired", "utc_ns": time.time_ns(), "last_end_ns": last})


def main():
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expires", type=int, required=True)
    parser.add_argument("--root", type=Path, default=Path("D:/theseus-hardware"))
    args = parser.parse_args()
    root = args.root
    if sys.stdout is None or sys.stderr is None:
        with open("NUL", "w", encoding="utf-8") as sink:
            sys.stdout = sys.stderr = sink
            run(root, args.expires)
    else:
        run(root, args.expires)


if __name__ == "__main__":
    main()
