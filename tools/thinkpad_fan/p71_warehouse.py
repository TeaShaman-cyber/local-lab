"""One-shot passive Windows collector; no device controls or automatic upload."""
import argparse
import hashlib
import json
import re
import tempfile
import time
from pathlib import Path

import hardware_warehouse as h
from snapshot import shared_open

MAX_FILE = 16 * 1024**2
FILES = ("TPFanControl.log", "TPFanControl_csv.txt", "TPFanControl_last_csv.txt")


def init(c):
    # Only the existing passive ETW import schema, not machine-specific samplers.
    c.execute("create table if not exists imports(sha varchar primary key, source varchar, bytes bigint,n bigint)")
    c.execute("create table if not exists events(sha varchar, ordinal bigint, timestamp_ns bigint, provider_id varchar, provider_name varchar,event_id integer,version integer,task integer,opcode integer,level integer,event json,primary key(sha,ordinal))")
    c.execute("create table if not exists capture_batches(sha varchar primary key,started_ns bigint,ended_ns bigint,events_lost bigint,buffers_lost bigint,mode varchar)")
    c.execute("create table if not exists trace_anchors(sha varchar primary key,tick_start bigint,tick_end bigint,offset_ns bigint,drift_ns bigint)")
    c.execute("""create table if not exists fan_file_snapshots(
        filename varchar, sha varchar, observed_ns bigint, bytes bigint, data blob,
        primary key(filename,sha))""")


def read_snapshot(path):
    with shared_open(path) as f:
        data = f.read(MAX_FILE+1)
    if len(data) > MAX_FILE:
        raise ValueError(f"{path.name} exceeds snapshot bound")
    return data[:data.rfind(b"\n")+1]


def import_logs(c, source, *, observed=None):
    added = 0
    for name in FILES:
        path = source/name
        if not path.is_file():
            continue
        data = read_snapshot(path)
        if not data:
            continue
        if observed is not None:
            observed.add(name)
        sha = hashlib.sha256(data).hexdigest()
        added += len(c.execute(
            "insert into fan_file_snapshots values (?,?,?,?,?) on conflict do nothing returning sha",
            [name,sha,time.time_ns(),len(data),data]).fetchall())
    return added


def collect(root, source, seconds):
    h.check_room(root)
    observed = set()
    with h.connect(root) as c:
        init(c)
        before = import_logs(c,source,observed=observed)
    result = {"result":"OK","new_snapshots":before,"etw_requested":seconds}
    if seconds:
        try:
            folder = h.capture(root, seconds, acpi_only=True)
            with h.connect(root) as c:
                h.check_room(root)
                h.import_trace(c,folder,mode="acpi-only/circular16MiB")
                result["capture"] = folder.name
        except Exception as exc:
            result.update(result="DEGRADED", capture_error=str(exc)[:300])
    with h.connect(root) as c:
        h.check_room(root)
        result["new_snapshots"] += import_logs(c,source,observed=observed)
        c.execute("checkpoint")
        result["snapshots"] = c.execute("select count(*) from fan_file_snapshots").fetchone()[0]
    result["current_files_observed"] = len(observed)
    if not observed:
        result["result"] = "DEGRADED"
        result["log_error"] = "No complete lines from the named TPFan files"
    return result


def valid_clock(value):
    match = re.fullmatch(r"([0-9]{1,2}):([0-9]{2}):([0-9]{2})(?: ([AP]M))?",value)
    if not match:
        return False
    hour,minute,second = map(int,match.group(1,2,3))
    return minute < 60 and second < 60 and (
        1 <= hour <= 12 if match.group(4) else hour < 24)



def safe_csv(data):
    # Upstream CSV reports displayed (possibly retained) RPM, NOT raw tach.
    # Local time-of-day lacks date/zone; do not fabricate UTC.
    for index,line in enumerate(data.splitlines()):
        fields = [v.strip() for v in line.decode("ascii",errors="replace").split(";")]
        if not fields or not valid_clock(fields[0]):
            continue
        if fields[-1] == "":
            fields.pop()
        if len(fields) < 5:
            continue
        if not re.fullmatch(r"[0-9]{1,5}/[0-9]{1,5}",fields[-3]):
            continue
        if not all(re.fullmatch(r"-?[0-9]{1,3}",v) for v in fields[1:-3]+fields[-2:]):
            continue
        a,b = map(int,fields[-3].split("/"))
        level,temp = map(int,fields[-2:])
        if max(a,b)>65535 or not 0<=level<=255 or not -128<=temp<=255:
            continue
        yield index,fields[0],a,b,level,temp,[int(v) for v in fields[1:-3]]


def share(root,target):
    """Explicit new database, no raw payloads or source paths."""
    import duckdb
    from acpi_summary import summarize

    if target.exists():
        raise FileExistsError(target)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp)/"share.duckdb"
        with duckdb.connect(str(root/"hardware.duckdb"),read_only=True) as source, duckdb.connect(str(staged)) as dest:
            dest.execute("""create table fan_csv(sha varchar, filename varchar, line integer,
                clock varchar, fan1_rpm_reported integer, fan2_rpm_reported integer,
                level_reported integer, switch_temp_reported integer, sensors_reported integer[])""")
            dest.execute("create table acpi_summary(report json)")
            cursor = source.execute(
                    "select filename,sha,data from fan_file_snapshots where filename in (?,?)",
                    list(FILES[1:]))
            total = 0
            while batch := cursor.fetchmany(1):
                name,sha,data = batch[0]
                rows = [(sha,name,*row) for row in safe_csv(data)]
                total += len(rows)
                if total > 500000:
                    raise ValueError("CSV export exceeds 500000-row bound")
                if rows:
                    dest.executemany("insert into fan_csv values (?,?,?,?,?,?,?,?,?)",rows)
            dest.execute("insert into acpi_summary values (?)",[json.dumps(summarize(source,64))])
            dest.execute("checkpoint")
        # Hard link is atomic and refuses to overwrite an existing export.
        target.hardlink_to(staged)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="directory containing TPFan logs")
    parser.add_argument("--output", type=Path, help="private local warehouse directory")
    parser.add_argument("--seconds", type=int, default=30, help="ACPI ETW duration, 0 for log-only")
    parser.add_argument("--share", type=Path, help="create a separate reviewed export, no upload")
    parser.add_argument("--self-test", action="store_true", help="check bundled native imports only")
    args = parser.parse_args()
    if args.self_test:
        import duckdb
        import pyarrow
        from pyetwkit._core import EtlReader
        print("Native imports OK", duckdb.__version__, pyarrow.__version__, EtlReader.__name__)
        return 0
    if args.output is None:
        return parser.error("--output is required")
    if args.share is not None:
        share(args.output,args.share)
        print("Export created locally; inspect before sharing",flush=True)
        return 0
    if args.source is None:
        return parser.error("--source is required for collection")
    if not 0 <= args.seconds <= 240 or not args.source.is_dir():
        return parser.error("source must exist and seconds must be 0..240")
    if args.source.resolve() == args.output.resolve():
        return parser.error("use a separate output directory")
    args.output.mkdir(parents=True,exist_ok=True)
    result = collect(args.output,args.source,args.seconds)
    print(json.dumps(result),flush=True)
    return 0 if result["result"] == "OK" else 1


if __name__ == "__main__":
    raise SystemExit(main())
