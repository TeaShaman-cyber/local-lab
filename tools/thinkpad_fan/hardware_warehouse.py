"""Bounded local Windows hardware telemetry warehouse; never controls devices."""
import argparse
import base64
import ctypes
import datetime as dt
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path("D:/theseus-hardware")
SOURCE = Path("E:/tpfan-qa/f4212a7-full-poll/TPFanControl.log")
GIB = 1024**3
BUDGET = 5*GIB
HEADROOM = GIB
RESERVE = 10*GIB
SESSION = "TheseusHardwareWarehouse"
ACPI_SESSION = "TheseusE490AcpiWarehouse"
FIELDS = """seq ok dispatch begin_ms end_ms handler now epoch poll_epoch ordered mode level ack ec_max ta ra tb rb rpm_a lo_a hi_a rpm_b lo_b hi_b cpu_valid cpu_time package hottest command_ok post_level post_pending""".split()
NS = "{http://schemas.microsoft.com/win/2004/08/events/event}"
CHANNELS = {
    "System": ("Netwtw06", "Netwtw04", "Netwtw08", "Netwtw10", "NDIS",
               "Microsoft-Windows-NDIS", "Microsoft-Windows-Kernel-Power",
               "Microsoft-Windows-Power-Troubleshooter", "Microsoft-Windows-Kernel-PnP",
               "Microsoft-Windows-Kernel-Processor-Power", "Microsoft-Windows-Kernel-Acpi",
               "Microsoft-Windows-WHEA-Logger", "ACPI", "disk", "stornvme", "storahci",
               "Microsoft-Windows-StorPort", "Microsoft-Windows-USB-USBHUB3"),
    "Microsoft-Windows-WLAN-AutoConfig/Operational": (),
    "Microsoft-Windows-USB-UCMUCSICX/Operational": (),
}
LIMIT = 5000

def room(used, free, budget, reserve, headroom):
    return used+headroom <= budget and free-headroom >= reserve

def check_room(root):
    used = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
    if not room(used, shutil.disk_usage(root).free, BUDGET, RESERVE, HEADROOM):
        raise RuntimeError("storage budget/reserve reached; collection paused, no deletion")

def utc_ns(t):
    m = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(?:Z|\+00:00)", t)
    if not m:
        raise ValueError(t)
    d = dt.datetime.fromisoformat(m[1])-dt.datetime(1970,1,1)
    return (d.days*86400+d.seconds)*10**9+int((m[2] or "").ljust(9,"0"))

def event_rows(xml, channel):
    root = ET.fromstring(xml)
    rows = []
    for e in root.iter(NS+"Event"):
        s = e.find(NS+"System")
        if s is None or s.findtext(NS+"Channel") != channel:
            raise ValueError("event channel mismatch")
        raw = ET.tostring(e, encoding="unicode")
        rows.append((hashlib.sha256(raw.encode()).hexdigest(),channel,
                     int(s.findtext(NS+"EventRecordID")),s.find(NS+"Provider").get("Name"),
                     int(s.findtext(NS+"EventID")),utc_ns(s.find(NS+"TimeCreated").get("SystemTime")),raw))
    return rows

def parse_polls(raw):
    rows=[]
    for line in raw.splitlines(keepends=True):
        if b"EcPair full " not in line or not line.endswith(b"\n"):
            continue
        m=re.fullmatch(rb"\[[^\r\n]+\] EcPair full (-?\d+(?:,-?\d+){30})\r?\n",line)
        if not m:
            raise ValueError("malformed full poll")
        row=tuple(map(int,m[1].split(b",")))
        if row[0]<=0 or (rows and row[0]<=rows[-1][0]):
            raise ValueError("sequence reset/duplicate: split service runs")
        rows.append(row)
    return rows

# A native service startup marker plus sequence one admits a new run.
# Merely seeing a duplicate or decreasing counter is not restart evidence.
STARTUP = re.compile(rb"\[[^\r\n]+\] Port backend: PawnIO [^\r\n]+\r?\n")
POLL_LINE = re.compile(rb"\[([^\r\n]+)\] EcPair full (-?\d+(?:,-?\d+){30})\r?\n")

def _poll_run_boundary(previous, row, startup, start):
    if previous is None or (row[0] > previous[0] and row[6] >= previous[6]):
        return False
    if row[0] != 1 or startup is None or startup <= start:
        raise ValueError("unmarked sequence reset/duplicate")
    return True


def split_poll_runs(raw):
    start=offset=0
    previous=None
    startup=None
    for line in raw.splitlines(keepends=True):
        if not line.endswith(b"\n"):
            break
        if STARTUP.fullmatch(line):
            startup=offset
        offset+=len(line)
        if b"EcPair full " not in line:
            continue
        match=POLL_LINE.fullmatch(line)
        if not match:
            raise ValueError("malformed full poll")
        row=tuple(map(int,match[2].split(b",")))
        if row[0]<=0:
            raise ValueError("invalid poll sequence")
        if _poll_run_boundary(previous, row, startup, start):
            yield raw[start:startup]
            start=startup
        previous=row
        startup=None
    # Do not associate a new service startup tail with the old run before
    # its first complete poll arrives.
    yield raw[start:startup] if previous is not None and startup is not None else raw[start:]


def poll_wall_times(raw):
    # Log timestamps are second-resolution local wall time. Only use them
    # as a coarse guard against cross-boot tick collisions, not exact timing.
    result=[]
    for line in raw.splitlines(keepends=True):
        m=POLL_LINE.fullmatch(line)
        if not m:
            continue
        seq=int(m[2].split(b",",1)[0])
        try:
            stamp=dt.datetime.strptime(m[1].decode("ascii"),"%d.%m.%Y %H:%M:%S")
            a,b=stamp.timestamp(),stamp.replace(fold=1).timestamp()
            ns=int(a)*10**9 if a==b else None
        except (ValueError,OverflowError,OSError):
            ns=None
        result.append((seq,ns))
    return result

def command(args, timeout=30):
    return subprocess.run(args,capture_output=True,timeout=timeout,check=False,
                          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))

def checked(args, timeout=30):
    r=command(args,timeout)
    if r.returncode:
        raise RuntimeError(f"{args[0]} {args[1]} rc={r.returncode}")
    return r.stdout

def connect(root):
    import duckdb
    return duckdb.connect(str(root/"hardware.duckdb"),config={
        "temp_directory":str(root/"tmp"),"max_temp_directory_size":"256MB",
        "memory_limit":"512MB","threads":2})

def insert(c, table, names, rows, conflict=False):
    import pyarrow as pa
    if not rows:
        return
    batch=pa.table({k:[r[i] for r in rows] for i,k in enumerate(names)})
    c.register("incoming",batch)
    try:
        c.execute("insert into "+table+" select * from incoming"+(" on conflict do nothing" if conflict else ""))
    finally:
        c.unregister("incoming")

def init(c):
    from r17_row_events import init_rows
    init_rows(c)
    from smart_events import init_smart
    init_smart(c)
    from cpu_limits import init_cpu_limits
    init_cpu_limits(c)
    c.execute("create table if not exists imports(sha varchar primary key, source varchar, bytes bigint,n bigint)")
    c.execute("create table if not exists events(sha varchar, ordinal bigint, timestamp_ns bigint, provider_id varchar, provider_name varchar,event_id integer,version integer,task integer,opcode integer,level integer,event json,primary key(sha,ordinal))")
    c.execute("create table if not exists polls(run_id varchar,"+",".join(k+" bigint" for k in FIELDS)+",primary key(run_id,seq))")
    c.execute(Path(__file__).with_name("hardware_quality.sql").read_text())
    c.execute("create table if not exists poll_wall_times(run_id varchar,seq bigint,wall_ns bigint,primary key(run_id,seq))")
    c.execute("create table if not exists poll_snapshots(sha varchar primary key,run_id varchar,bytes bigint,n bigint)")
    c.execute("create table if not exists trace_anchors(sha varchar primary key,tick_start bigint,tick_end bigint,offset_ns bigint,drift_ns bigint)")
    c.execute("create table if not exists windows_events(event_key varchar primary key,channel varchar,record_id bigint,provider varchar,event_id integer,timestamp_ns bigint,xml varchar)")
    c.execute("create table if not exists windows_batches(channel varchar,query_ns bigint,lookback_ms bigint,n bigint,capped boolean)")
    c.execute("create table if not exists capture_batches(sha varchar primary key,started_ns bigint,ended_ns bigint,events_lost bigint,buffers_lost bigint,mode varchar)")
    c.execute("create or replace view hardware_timeline as select timestamp_ns,provider_name as provider,event_id,'ETW' as source from events union all select timestamp_ns,provider,event_id,'EventLog' from windows_events")
    c.execute("""CREATE OR REPLACE VIEW acpi_activity AS
        SELECT sha,ordinal,timestamp_ns,event_id,version,
          try_cast(json_extract_string(event,'$.process_id') AS BIGINT) process_id,
          try_cast(json_extract_string(event,'$.thread_id') AS BIGINT) thread_id,
          CASE WHEN version=0 AND event_id IN (7,23)
            THEN json_extract_string(event,'$.properties.AmlMethodName') END method_name,
          CASE WHEN version=0 AND event_id=7
            THEN try_cast(json_extract_string(event,'$.properties.AmlMethodState') AS BIGINT) END method_state,
          CASE WHEN version=0 AND event_id=7
            THEN try_cast(json_extract_string(event,'$.properties.AmlElapsedTime') AS BIGINT) END elapsed_raw,
          CASE WHEN version=0 AND event_id=23
            THEN try_cast(json_extract_string(event,'$.properties.Frequency') AS BIGINT) END frequency_raw,
          CASE WHEN version=0 AND event_id=11
            THEN json_extract_string(event,'$.properties.ThermalZoneDeviceInstance') END thermal_zone,
          CASE WHEN version=0 AND event_id=11
            THEN try_cast(json_extract_string(event,'$.properties.Temperature') AS BIGINT) END temperature_raw
        FROM events WHERE lower(trim(provider_id,'{}'))='c514638f-7723-485b-bcfc-96565d735d4a'""")

def read_windows_batch(channel, providers, last):
    now=time.time_ns()
    lookback=min(7*86400000,max(3600000,(now-last)//1000000+3600000)) if last else 7*86400000
    cond=" and ("+" or ".join('Provider[@Name="'+p+'"]' for p in providers)+")" if providers else ""
    query=f"*[System[TimeCreated[timediff(@SystemTime)<={lookback}]{cond}]]"
    data=checked(["wevtutil","qe",channel,"/q:"+query,"/rd:true",f"/c:{LIMIT}","/f:xml","/e:Events","/uni:true"],45)
    if len(data)>32*1024**2:
        raise RuntimeError("event query exceeds 32MiB")
    rows=event_rows(data.decode("utf-16"),channel) if data.strip() else []
    return rows,now,lookback


def import_windows(c):
    for channel, providers in CHANNELS.items():
        last=c.execute("select max(query_ns) from windows_batches where channel=? and not capped",[channel]).fetchone()[0]
        rows,now,lookback=read_windows_batch(channel,providers,last)
        c.execute("begin")
        try:
            insert(c,"windows_events",["event_key","channel","record_id","provider","event_id","timestamp_ns","xml"],rows,True)
            c.execute("insert into windows_batches values (?,?,?,?,?)",[channel,now,lookback,len(rows),len(rows)>=LIMIT])
            c.execute("commit")
        except Exception:
            c.execute("rollback")
            raise
        print("EVENTLOG",channel,len(rows),"CAPPED" if len(rows)>=LIMIT else "OK",flush=True)

def _read_poll_snapshot(source):
    from snapshot import shared_open
    with shared_open(source) as f:
        raw=f.read(128*1024**2+1)
    if len(raw)>128*1024**2:
        raise RuntimeError("poll snapshot exceeds 128MiB; split before import")
    return raw


def _import_poll_segments(c, source, segments):
    c.execute("begin")
    try:
        for index,(chunk,rows) in enumerate(segments):
            import_poll_run(c,source,chunk,rows,appended=index>0)
        c.execute("commit")
    except Exception:
        c.execute("rollback")
        raise


def import_polls(c, source, identity_source=None):
    raw=_read_poll_snapshot(source)
    identity=identity_source or source
    # R17 failure evidence is independent of a completed ordinary poll.
    # Commit it even if the service exits before its first full-poll record.
    from r17_row_events import import_tpfan_rows
    c.execute("begin")
    try:
        observed=import_tpfan_rows(c,raw,identity)
        c.execute("commit")
    except Exception:
        c.execute("rollback")
        raise
    # Validate all run boundaries before inserting any generation.
    segments=[(chunk,parse_polls(chunk)) for chunk in split_poll_runs(raw)]
    if not segments or any(not rows for _,rows in segments):
        if observed and not any(rows for _,rows in segments):
            print("R17_ONLY",observed,flush=True)
            return
        raise RuntimeError("no full polls")
    _import_poll_segments(c,identity,segments)
    print("POLLS",sum(len(rows) for _,rows in segments),"RUNS",len(segments),flush=True)

def poll_run_id(source, raw, rows, appended=False):
    run=hashlib.sha256((str(source)+"|"+",".join(map(str,rows[0]))).encode()).hexdigest()
    if appended:
        # Preserve the original segment identity for historical imports.
        # An appended run starts at its observed backend marker, so its ID
        # is stable on growth and on replay of the complete rotated archive.
        startup=raw.splitlines(keepends=True)[0]
        if not STARTUP.fullmatch(startup):
            raise ValueError("missing appended run boundary")
        first=next(line for line in raw.splitlines(keepends=True) if POLL_LINE.fullmatch(line))
        run=hashlib.sha256(b"appended-v1|"+run.encode()+b"|"+startup+first).hexdigest()
    return run


def import_poll_run(c, source, raw, rows, appended=False):
    import pyarrow as pa
    from smart_events import import_smart, parse_smart
    run=poll_run_id(source,raw,rows,appended)
    smart = parse_smart(raw, [dict(zip(FIELDS, row)) for row in rows])
    c.register("incoming_polls",pa.table({"run_id":[run]*len(rows),**{k:[r[i] for r in rows] for i,k in enumerate(FIELDS)}}))
    try:
        comparison=" or ".join("p."+k+" is distinct from b."+k for k in FIELDS[1:])
        if c.execute("select count(*) from polls p join incoming_polls b using(run_id,seq) where "+comparison).fetchone()[0]:
            raise ValueError("conflicting poll evidence")
        c.execute("insert into polls select * from incoming_polls on conflict do nothing")
    finally:
        c.unregister("incoming_polls")
    wall=poll_wall_times(raw)
    c.register("incoming_wall",pa.table({"run_id":[run]*len(wall),"seq":[v[0] for v in wall],"wall_ns":pa.array([v[1] for v in wall],type=pa.int64())}))
    try:
        if c.execute("select count(*) from poll_wall_times p join incoming_wall b using(run_id,seq) where p.wall_ns is distinct from b.wall_ns").fetchone()[0]:
            raise ValueError("conflicting poll wall time")
        c.execute("insert into poll_wall_times select * from incoming_wall on conflict do nothing")
    finally:
        c.unregister("incoming_wall")
    import_smart(c,run,smart)
    c.execute("insert into poll_snapshots values (?,?,?,?) on conflict do nothing",[hashlib.sha256(raw).hexdigest(),run,len(raw),len(rows)])

def anchor():
    tick=ctypes.windll.kernel32.GetTickCount64
    tick.restype=ctypes.c_ulonglong
    a=tick()
    w=time.time_ns()
    b=tick()
    return {"tick_before":a,"tick_after":b,"unix_ns":w}

def offset(a):
    return a["unix_ns"]-(a["tick_before"]+a["tick_after"])*500000

def capture(root, seconds, *, acpi_only=False):
    if not 1 <= seconds <= 240:
        raise ValueError("capture seconds must be 1..240")
    session_name = ACPI_SESSION if acpi_only else SESSION
    # Dedicated name; if it already exists, do not take over an unknown writer.
    if command(["logman","query",session_name,"-ets"]).returncode==0:
        raise RuntimeError("owned session already running; inspect before recovery")
    folder=root/("acpi-etl" if acpi_only else "etl")/("segment-"+str(time.time_ns()))
    folder.mkdir(parents=True)
    path=folder/"hardware.etl"
    profile=Path(__file__).with_name("hardware_providers_e490.txt" if acpi_only else "hardware_providers.txt")
    shutil.copyfile(profile,folder/"providers.txt")
    checked(["logman","start",session_name,"-pf",str(folder/"providers.txt"),"-o",str(path),"-f","bincirc","-max","16","-ets"])
    try:
        a=anchor()
        session=checked(["logman","query",session_name,"-ets"])
        (folder/"session.txt").write_bytes(session)
        if any(line.split()[0].encode().lower() not in session.lower()
               for line in (folder/"providers.txt").read_text().splitlines() if line.strip()):
            raise RuntimeError("provider readback mismatch")
        if acpi_only:
            time.sleep(seconds)
        else:
            from cpu_limits import collect_interval
            from cpu_limits_windows import PlatformReader
            cpu_batch = collect_interval(seconds, PlatformReader)
        b=anchor()
    finally:
        checked(["logman","stop",session_name,"-ets"])
    if acpi_only:
        if command(["logman","query",session_name,"-ets"]).returncode == 0:
            raise RuntimeError("ACPI trace session still active")
        if not path.is_file() or not path.stat().st_size:
            raise RuntimeError("ACPI trace file missing or empty")
    else:
        (folder/"cpu-limits.json").write_text(json.dumps(cpu_batch), encoding="utf-8")
    (folder/"anchors.json").write_text(json.dumps([a,b]))
    return folder

def json_default(v):
    if isinstance(v,bytes):
        return {"encoding":"base64","data":base64.b64encode(v).decode("ascii")}
    raise TypeError(type(v).__name__)

def _etl_rows(sha, events):
    rows=[]
    lost=buflost=None
    for i,e in enumerate(events):
        v=e.to_dict()
        prop=v["properties"]
        if v["provider_name"]=="MSNT_SystemTrace" and "EventsLost" in prop:
            lost,buflost=prop["EventsLost"],prop["BuffersLost"]
        rows.append((sha,i,utc_ns(v["timestamp"]),v["provider_id"],v["provider_name"],v["event_id"],v["version"],v["task"],v["opcode"],v["level"],json.dumps(v,default=json_default,ensure_ascii=False)))
    return rows,lost,buflost


def import_trace(c,folder, *, mode="circular16MiB", before_write=None):
    from etl_archive import decoder_path, identity, read_trace
    from pyetwkit._core import EtlReader

    p=folder/"hardware.etl"
    raw=read_trace(folder)
    h=identity(raw)
    if c.execute("select count(*) from imports where sha=?",[h]).fetchone()[0]:
        return
    a,b=json.loads((folder/"anchors.json").read_text())
    drift=abs(offset(b)-offset(a))
    with decoder_path(folder,h) as decoded:
        events=EtlReader(str(decoded)).read_all()
    if not events or len(events)>200000:
        raise RuntimeError("trace empty or exceeds event bound; retained")
    rows,lost,buflost=_etl_rows(h,events)
    if before_write is not None:
        before_write()
    c.execute("begin")
    try:
        insert(c,"events",["sha","ordinal","timestamp_ns","provider_id","provider_name","event_id","version","task","opcode","level","event"],rows)
        c.execute("insert into imports values (?,?,?,?)",[h,str(p),len(raw),len(rows)])
        c.execute("insert into capture_batches values (?,?,?,?,?,?)",[h,a["unix_ns"],b["unix_ns"],lost,buflost,mode])
        if drift<=32000000 and b["tick_before"]>a["tick_after"]:
            c.execute("insert into trace_anchors values (?,?,?,?,?)",[h,a["tick_after"],b["tick_before"],offset(a),drift])
        c.execute("commit")
    except Exception:
        c.execute("rollback")
        raise
    print("ETL",len(rows),"lost",lost,buflost,"drift_ns",drift,flush=True)

def import_completed_segments(c, root, *, cpu_postgres=False):
    from cpu_limits import try_import_cpu_limits

    started = time.monotonic()
    scans = segments = 0
    scan_seconds = 0.0

    def guard():
        nonlocal scans, scan_seconds
        begin = time.monotonic()
        try:
            check_room(root)
        except OSError as exc:
            raise RuntimeError("storage budget check unavailable") from exc
        finally:
            scans += 1
            scan_seconds += time.monotonic() - begin

    for folder in sorted((root/"etl").glob("segment-*")):
        if (folder/"anchors.json").is_file():
            segments += 1
            import_trace(c, folder, before_write=guard)
            if not cpu_postgres:
                try_import_cpu_limits(c, folder, before_write=guard)
    print("ETL_IMPORT_TIMING", json.dumps({"segments": segments, "budget_scans": scans,
          "budget_seconds": scan_seconds, "elapsed_seconds": time.monotonic()-started}), flush=True)


def stage_thermal(c, cutoff_ns):
    try:
        from thermal_pg import read_warehouse
        return read_warehouse(c, cutoff_ns)
    except Exception as exc:
        print("THERMAL_STAGE_DEGRADED", type(exc).__name__, flush=True)
        return {}


def deliver_thermal(root, data, cutoff_ns):
    try:
        from thermal_pg import mirror_committed
        mirror_committed(root, data, cutoff_ns)
    except Exception as exc:
        print("THERMAL_MIRROR_DEGRADED", type(exc).__name__, flush=True)


def import_direct_cpu(root):
    try:
        from cpu_pg import import_completed
        import_completed(root)
    except Exception as exc:
        print("CPU_POSTGRES_DEGRADED", type(exc).__name__, flush=True)
        return exc
    return None


def import_direct_polls(root, source):
    try:
        from polls_pg import import_log
        import_log(root, source)
    except Exception as exc:
        print("POLLS_POSTGRES_DEGRADED", type(exc).__name__, flush=True)
        return exc
    return None


def import_optional_acoustic(c, root):
    # Optional exporter failure must not invalidate committed base telemetry.
    if (root/"acoustic-import.enabled").is_file():
        try:
            from acoustic_ingest import import_optional
            import_optional(c, root)
        except Exception as exc:
            print("ACOUSTIC_DEGRADED", str(exc)[:200], flush=True)


def import_remaining_legacy(a, root, source):
    mirror_data = {}
    cutoff_ns = time.time_ns() - 3600*10**9
    check_room(root)
    with connect(root) as c:
        init(c)
        if a.cpu_postgres:
            import_completed_segments(c, root, cpu_postgres=True)
        else:
            import_completed_segments(c, root)
        check_room(root)
        import_windows(c)
        if not a.polls_postgres:
            import_polls(c,source)
            from r17_row_events import import_rows
            import_rows(c, root/"r17-row-spool")
        import_optional_acoustic(c, root)
        c.execute("checkpoint")
        print("WAREHOUSE",c.execute("select (select count(*) from events),(select count(*) from windows_events),(select count(*) from polls)").fetchone(),flush=True)
        if a.mirror_thermal:
            mirror_data = stage_thermal(c, cutoff_ns)
    if a.mirror_thermal:
        deliver_thermal(root, mirror_data, cutoff_ns)


def import_all_postgres(root, source):
    from remaining_pg import import_remaining

    cpu_failure = import_direct_cpu(root)
    poll_failure = import_direct_polls(root, source)
    import_remaining(root)
    if cpu_failure is not None:
        raise RuntimeError("direct CPU import failed; raw sidecars retained") from cpu_failure
    if poll_failure is not None:
        raise RuntimeError("direct poll import failed; raw log retained") from poll_failure


def main(argv=None, *, root=None, source=None):
    root = ROOT if root is None else root
    source = SOURCE if source is None else source
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seconds",type=int,default=240)
    p.add_argument("--import-only",action="store_true")
    p.add_argument("--mirror-thermal",action="store_true", help="Mirror committed recent numeric data to local PostgreSQL")
    p.add_argument("--cpu-postgres",action="store_true", help="Write raw CPU sidecars directly to PostgreSQL")
    p.add_argument("--polls-postgres",action="store_true", help="Write raw polls and linked observations directly to PostgreSQL")
    p.add_argument("--postgres",action="store_true", help="All L14 live SQL writes go directly to PostgreSQL")
    a=p.parse_args(argv)
    if (a.cpu_postgres or a.polls_postgres or a.postgres) and a.mirror_thermal:
        p.error("direct CPU ingestion and legacy mirror are mutually exclusive")
    if not 1<=a.seconds<=240:
        p.error("seconds must be 1..240")
    check_room(root)
    if not a.import_only:
        capture(root,a.seconds)
    if a.postgres:
        import_all_postgres(root, source)
        return
    cpu_failure = import_direct_cpu(root) if a.cpu_postgres else None
    poll_failure = import_direct_polls(root,source) if a.polls_postgres else None
    import_remaining_legacy(a, root, source)
    if cpu_failure is not None:
        raise RuntimeError("direct CPU import failed; raw sidecars retained") from cpu_failure
    if poll_failure is not None:
        raise RuntimeError("direct poll import failed; raw log retained") from poll_failure

if __name__=="__main__":
    # pythonw has no standard streams. Keep one bounded per-run diagnostic log.
    if sys.stdout is None or sys.stderr is None:
        stream=(ROOT/"warehouse-run.log").open("w",encoding="utf-8",buffering=1)
        sys.stdout=sys.stderr=stream
    started=time.time_ns()
    status={"started_ns":started,"result":"FAILED"}
    try:
        main()
        status["result"]="OK"
    except Exception as exc:
        status["error"]=str(exc)[:2000]
        raise
    finally:
        status["ended_ns"]=time.time_ns()
        temp=ROOT/"last-run.tmp"
        temp.write_text(json.dumps(status))
        temp.replace(ROOT/"last-run.json")
