"""E490 Windows acquisition to local WSL PostgreSQL; no live DuckDB writer."""
import argparse
import contextlib
import json
import subprocess
import time
from pathlib import Path

import cpu_pg
import esif_pg
import hardware_warehouse as hw
import polls_pg as polls
import remaining_pg as remaining
import thermal_pg
from cpu_limits import collect_interval
from cpu_limits_windows import MmioReader, PlatformReader, Reader

DISTRO = "Ubuntu-24.04"
ROLES = ("telemetry_reader", "telemetry_ingest")
TRACE_LIMIT = 12


def psql(role, *, sql=None, data=None, timeout=30):
    """Same transaction contract as cpu_pg.psql, with local peer authentication."""
    if role not in ROLES or (sql is not None and data is not None):
        raise ValueError("unsupported WSL SQL operation")
    args = ["wsl.exe", "-d", DISTRO, "--", "psql", "-X", "-q", "-U", role,
            "-d", "thermal", "-v", "ON_ERROR_STOP=1", "-At"]
    if sql is not None:
        args += ["-c", sql]
    result = subprocess.run(args, input=data, capture_output=True, timeout=timeout,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise RuntimeError("WSL PostgreSQL operation failed: " +
                           result.stderr.decode(errors="replace")[-1000:])
    return result.stdout


def catalog_legacy(root):
    """Record only already-committed historical E490 traces, preserving original files."""
    import duckdb
    with duckdb.connect(str(root / "hardware.duckdb"), read_only=True) as conn:
        rows = conn.execute("""SELECT i.sha,i.source,i.bytes,i.n FROM imports i
            JOIN capture_batches c USING(sha)
            WHERE i.sha NOT IN (SELECT sha FROM capture_batches
                ORDER BY started_ns DESC NULLS LAST,sha LIMIT 3)
            ORDER BY i.sha""").fetchall()
    if any(len(r[0]) != 64 for r in rows):
        raise ValueError("invalid archive identity")
    remaining.deliver({"etl_archive": rows})
    return len(rows)


def import_capture(folder, sha):
    batch = remaining.compact_trace(folder, sha)
    mode = "acpi-only/circular16MiB"
    batch["capture_batches"] = [(*row[:-1], mode) for row in batch["capture_batches"]]
    for _, _, report in batch["acpi_reports"]:
        report["mode"] = mode
    remaining.deliver(batch)


def import_traces(root):
    known = remaining.known_traces()
    count = incomplete = pending = 0
    for folder in sorted((root / "acpi-etl").glob("segment-*")):
        if not (folder / "anchors.json").is_file():
            incomplete += 1
            continue
        sha = remaining.trace_identity(folder)
        if sha in known:
            continue
        if count >= TRACE_LIMIT:
            pending += 1
            continue
        import_capture(folder, sha)
        known.add(sha)
        count += 1
    return count, incomplete, pending


def collect_cpu(warehouse, seconds):
    """Reuse the L14 readers, validator and immutable CPU sidecar schema."""
    modules = warehouse.parent / "msr-probe-348"
    msr = Reader()
    msr.module = modules / "IntelMSR-0.2.12.bin"
    mmio = MmioReader()
    mmio.module = modules / "IntelMCHBAR-0.2.12.bin"
    target = warehouse / "cpu-msr" / "etl"
    identity = str(time.time_ns())
    pending = target / ("pending-" + identity)
    pending.mkdir(parents=True)
    begin = hw.anchor()
    batch = collect_interval(seconds, lambda: PlatformReader(lambda: msr, lambda: mmio))
    end = hw.anchor()
    (pending / "cpu-limits.json").write_text(json.dumps(batch), encoding="utf-8")
    (pending / "anchors.json").write_text(json.dumps([begin, end]), encoding="utf-8")
    pending.rename(target / ("segment-" + identity))
    return {"status": batch["status"], "samples": len(batch["samples"]),
            "mmio_ok": sum(row.get("mmio", {}).get("status") == "ok" for row in batch["samples"])}


def send_esif(table, rows, *, deadline=None):
    if table != "esif":
        raise ValueError("unsupported ESIF table")
    timeout = 30 if deadline is None else min(30, deadline-time.monotonic())
    if timeout <= 0:
        raise TimeoutError("ESIF import deadline reached")
    psql("telemetry_ingest", data=thermal_pg.batch_sql(table, rows).encode(), timeout=timeout)


def collect_esif(warehouse):
    try:
        return esif_pg.run_capture(warehouse / "esif-observations" / "raw", 5, 2,
                                   channels=7, sender=send_esif)
    except SystemExit as exc:
        raise RuntimeError("ESIF and THM0 unavailable; raw batch retained") from exc


def run(root, seconds, *, capture=True, cpu_seconds=0, acoustic=False, esif=False):
    warehouse = root / "warehouse"
    status = {"result": "OK", "stages": {}}
    operations = [
        ("polls", lambda: polls.import_log(warehouse, root / "TPFan" / "TPFanControl.log")),
        ("windows_events", remaining.import_windows),
    ]
    if capture:
        operations.append(("capture", lambda: str(hw.capture(warehouse, seconds, acpi_only=True).name)))
    operations.append(("traces", lambda: import_traces(warehouse)))
    if cpu_seconds:
        if capture:
            operations.append(("cpu_capture", lambda: collect_cpu(warehouse, cpu_seconds)))
        operations.append(("cpu_import", lambda: cpu_pg.import_completed(warehouse / "cpu-msr")))
    if esif:
        if capture:
            operations.append(("esif_capture", lambda: collect_esif(warehouse)))
        elif (warehouse / "esif-observations" / "raw").is_dir():
            operations.append(("esif_import", lambda: esif_pg.deliver_pending(
                warehouse / "esif-observations" / "raw", time.monotonic()+57, sender=send_esif)))
    if acoustic:
        operations.append(("acoustic_import", lambda: remaining.import_acoustic(warehouse)))
    hw.check_room(warehouse)
    for name, operation in operations:
        try:
            result = operation()
            status["stages"][name] = {"result": "OK", "detail": result}
            if ((name == "traces" and any(result[1:]))
                    or (name == "cpu_capture" and result["status"] != "ok")
                    or (name == "acoustic_import" and result[1])):
                status["stages"][name]["result"] = "DEGRADED"
                status["result"] = "DEGRADED"
        except Exception as exc:
            status["stages"][name] = {"result": "FAILED", "error": str(exc)[:1000]}
            status["result"] = "DEGRADED"
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=30)
    parser.add_argument("--cpu-seconds", type=int, default=0)
    parser.add_argument("--acoustic", action="store_true")
    parser.add_argument("--esif", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--catalog-legacy", action="store_true")
    mode.add_argument("--import-only", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.seconds <= 240:
        parser.error("seconds must be 1..240")
    if not 0 <= args.cpu_seconds <= 180:
        parser.error("cpu-seconds must be 0..180")
    cpu_pg.psql = psql  # Explicit process-local transport; L14 Docker route unchanged.
    warehouse = args.root / "warehouse"
    if args.catalog_legacy:
        print("CATALOG", catalog_legacy(warehouse))
        return 0
    status = {"started_ns": time.time_ns(), "result": "FAILED", "mode": "wsl-postgres"}
    try:
        with (warehouse / "wsl-warehouse-run.log").open("w", encoding="utf-8", buffering=1) as log, \
                contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            status.update(run(args.root, args.seconds, capture=not args.import_only,
                              cpu_seconds=args.cpu_seconds, acoustic=args.acoustic, esif=args.esif))
    except Exception as exc:
        status["error"] = str(exc)[:1000]
    finally:
        status["ended_ns"] = time.time_ns()
        tmp = warehouse / "wsl-warehouse-last.tmp"
        tmp.write_text(json.dumps(status), encoding="utf-8")
        tmp.replace(warehouse / "wsl-warehouse-last.json")
    return 0 if status["result"] == "OK" else 1


if __name__ == "__main__":
    raise SystemExit(main())
