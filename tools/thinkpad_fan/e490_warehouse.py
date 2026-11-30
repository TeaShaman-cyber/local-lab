"""E490 passive ACPI ETW collection in the existing hardware warehouse."""
import argparse
import contextlib
import json
import time
from pathlib import Path

import hardware_warehouse as h


def import_segments(root, folders):
    if not folders:
        return
    with h.connect(root) as c:
        h.init(c)
        for folder in folders:
            h.check_room(root)
            if not (folder/"anchors.json").is_file():
                raise RuntimeError(f"incomplete ACPI capture retained: {folder.name}")
            h.import_trace(c, folder, mode="acpi-only/circular16MiB")
        c.execute("checkpoint")


def run(root, seconds):
    """Commit base telemetry independently before attempting optional ETW."""
    warehouse = root/"warehouse"
    h.main(["--import-only"], root=warehouse, source=root/"TPFan"/"TPFanControl.log")
    try:
        h.check_room(warehouse)
        import_segments(warehouse, sorted((warehouse/"acpi-etl").glob("segment-*")))
        h.check_room(warehouse)
        folder = h.capture(warehouse, seconds, acpi_only=True)
        import_segments(warehouse, [folder])
        return {"result": "OK", "capture": folder.name}
    except Exception as exc:
        return {"result": "DEGRADED", "capture_error": str(exc)[:2000]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=30)
    args = parser.parse_args()
    if not 1 <= args.seconds <= 240:
        parser.error("seconds must be 1..240")
    root = args.root/"warehouse"
    status = {"started_ns": time.time_ns(), "result": "FAILED", "mode": "acpi-etw+import"}
    try:
        with (root/"warehouse-run.log").open("w", encoding="utf-8", buffering=1) as log, \
                contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            try:
                status.update(run(args.root, args.seconds))
            except Exception as exc:
                status["error"] = str(exc)[:2000]
                raise
            finally:
                print(json.dumps(status), flush=True)
    finally:
        status["ended_ns"] = time.time_ns()
        tmp = root/"last-run.tmp"
        tmp.write_text(json.dumps(status), encoding="utf-8")
        tmp.replace(root/"last-run.json")
    return 0 if status["result"] == "OK" else 1


if __name__ == "__main__":
    raise SystemExit(main())
