"""Publish bounded ACPI capture aggregates; never read hardware or send credentials."""
import argparse
import datetime as dt
import json
import os
import re
from pathlib import Path

from acpi_summary import summarize

PROFILE_PATHS = {
    "l14": (Path("D:/theseus-hardware/hardware.duckdb"), Path("E:/tpfan-qa/telemetry/spool/acpi")),
    "e490": (Path("C:/Theseus/E490/warehouse/hardware.duckdb"), Path("C:/Theseus/E490/warehouse/acpi-spool")),
}
PLATFORMS = tuple(PROFILE_PATHS)
MAX_FILE_BYTES = 4*1024**2
MAX_SPOOL_BYTES = 64*1024**2
MAX_LINE_BYTES = 64*1024


def make_row(platform, capture):
    sha = capture["sha"]
    start = capture["started_ns"]
    if not re.fullmatch(r"[a-f0-9]{64}", sha) or type(start) is not int or start < 0:
        raise ValueError("invalid capture identity or start time")
    day = dt.datetime.fromtimestamp(start//10**9, dt.timezone.utc).date()
    methods = capture["methods"]
    gpe = capture["unexpected_gpe"]
    fields = ("sha", "started_ns", "ended_ns", "duration_ns", "events_lost", "buffers_lost",
              "provider_records", "unclassified_records")
    row = {k: capture[k] for k in fields}
    mode = capture["mode"]
    row.update({"mode": mode if mode in ("circular16MiB", "acpi-only/circular16MiB") else None,
           "methods": [{k: m[k] for k in ("name", "starts", "ends", "frequency_records")} for m in methods],
           "unexpected_gpe": [{k: m[k] for k in ("register", "mask", "records")} for m in gpe],
           "schema": 1, "platform": platform,
           "l6f_starts": sum(m["starts"] for m in methods if m["name"] == r"\_GPE._L6F")
           if any(m["starts"] for m in methods) else None,
           "gpe9_mask4_records": sum(m["records"] for m in gpe if m["register"] == 9 and m["mask"] == 4)
           if gpe else None})
    return f"acpi-{platform}-{day}.jsonl", row


def append_row(path, row, spool_bytes):
    if path.exists() and path.stat().st_size>MAX_FILE_BYTES:
        raise RuntimeError("ACPI spool file exceeds budget")
    old = path.read_bytes() if path.exists() else b""
    if old and not old.endswith(b"\n"):
        raise ValueError("partial spool line; retain for repair")
    for line in old.splitlines():
        previous = json.loads(line)
        if previous["sha"] == row["sha"]:
            if previous != row:
                raise ValueError("conflicting capture aggregate")
            return 0
    data = (json.dumps(row, ensure_ascii=True, separators=(",", ":"), sort_keys=True)+"\n").encode("ascii")
    if len(data)>MAX_LINE_BYTES or len(old)+len(data)>MAX_FILE_BYTES or spool_bytes+len(data)>MAX_SPOOL_BYTES:
        raise RuntimeError("ACPI spool budget reached; retain existing records")
    with path.open("ab") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    return len(data)


def publish(platform, report):
    if platform not in PLATFORMS or report["schema"] != 1:
        raise ValueError("unsupported platform or schema")
    spool = PROFILE_PATHS[platform][1]
    spool.mkdir(parents=True, exist_ok=True)
    lock = spool/".acpi-writer.lock"
    with lock.open("x"):
        pass
    try:
        total = sum(p.stat().st_size for p in spool.glob("acpi-*.jsonl"))
        count = 0
        for capture in reversed(report["captures"]):
            filename, row = make_row(platform, capture)
            added = append_row(spool/filename, row, total)
            total += added
            count += int(added>0)
        return count
    finally:
        lock.unlink()


def main():
    import duckdb

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("platform", choices=PLATFORMS)
    p.add_argument("--limit", type=int, default=3)
    p.add_argument("--postgres", action="store_true", help="Read L14 live data from PostgreSQL")
    args = p.parse_args()
    if args.postgres and args.platform != "l14":
        p.error("PostgreSQL route is L14 only")
    if args.postgres:
        from acpi_summary import summarize_postgres
        report = summarize_postgres(args.limit)
    else:
        with duckdb.connect(str(PROFILE_PATHS[args.platform][0]), read_only=True) as c:
            c.execute("set threads=2")
            c.execute("begin")
            report = summarize(c, args.limit)
            c.execute("commit")
    print(json.dumps({"published": publish(args.platform, report),
                      "captures": len(report["captures"])}))


if __name__ == "__main__":
    main()
