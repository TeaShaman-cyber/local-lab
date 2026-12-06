"""Collect ESIF into PostgreSQL; raw files are evidence and retry input, not a second DB."""
import argparse
import json
import os
import re
import time
import uuid

import esif_store
import thermal_pg

ROOT = esif_store.ROOT / "raw"
CAP = 64 * 1024 * 1024
BATCH_CAP = 16 * 1024


def batch_rows(capture, frames):
    if not re.fullmatch(r"[0-9a-f]{32}", capture) or not isinstance(frames, list) or not 1 <= len(frames) <= 10:
        raise ValueError("invalid ESIF batch")
    return [esif_store.frame_row(capture, seq, f) for seq, f in enumerate(frames)]


def persist(root, capture, frames):
    batch_rows(capture, frames)
    raw = json.dumps({"capture": capture, "frames": frames}, allow_nan=False, separators=(",", ":")).encode()
    if len(raw) > BATCH_CAP:
        raise ValueError("ESIF batch exceeds bound")
    temp = root / (capture+".tmp")
    with temp.open("xb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    temp.rename(root / (capture+".pending.json"))


def deliver_pending(root, deadline, *, sender=None):
    sender = sender or thermal_pg.send
    for path in sorted(root.glob("*.pending.json"), key=lambda p: (p.stat().st_mtime_ns, p.name)):
        if path.stat().st_size > BATCH_CAP:
            raise ValueError("pending ESIF batch exceeds bound")
        data = json.loads(path.read_bytes())
        capture = data["capture"]
        if path.name != capture+".pending.json":
            raise ValueError("pending ESIF identity mismatch")
        rows = batch_rows(capture, data["frames"])
        sender("esif", rows, deadline=deadline)
        path.rename(root / (capture+".json"))


def run_capture(root, samples, interval, *, channels=8, sender=None):
    deadline = time.monotonic() + 57
    root.mkdir(exist_ok=True, parents=True)
    if sum(p.stat().st_size for p in root.iterdir() if p.is_file()) + BATCH_CAP > CAP:
        raise RuntimeError("ESIF raw archive cap reached")
    frames = esif_store.collect_frames(samples, interval, timeout=51, channels=channels)
    capture = uuid.uuid4().hex
    persist(root, capture, frames)
    deliver_pending(root, deadline, sender=sender)
    esif_ok = sum(f["esif_status"] == "ok" for f in frames)
    thm0_ok = sum(f["thm0_status"] == "ok" for f in frames)
    print(json.dumps({"capture": capture, "rows": len(frames), "esif_ok": esif_ok, "thm0_ok": thm0_ok}))
    if not esif_ok and not thm0_ok:
        raise SystemExit(2)
    return capture


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=10, choices=range(1,11))
    parser.add_argument("--interval", type=int, default=5, choices=range(1,6))
    args = parser.parse_args(argv)
    run_capture(ROOT, args.samples, args.interval)


if __name__ == "__main__":
    main()
