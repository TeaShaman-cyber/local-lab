"""Direct L14 ETL, EventLog and numeric acoustic ingestion; no local SQL writer."""
import argparse
import hashlib
import json

import acoustic_ingest as acoustic
import cpu_pg as pg
import hardware_warehouse as hw
import polls_pg
from acpi_summary import summarize_rows

SPECS = {
    "acpi_reports": (("sha","schema_version","report"),("sha",)),
    "events": (tuple("sha ordinal timestamp_ns provider_id provider_name event_id version task opcode level event".split()),("sha","ordinal")),
    "imports": (("sha","source","bytes","n"),("sha",)),
    "capture_batches": (("sha","started_ns","ended_ns","events_lost","buffers_lost","mode"),("sha",)),
    "trace_anchors": (("sha","tick_start","tick_end","offset_ns","drift_ns"),("sha",)),
    "etl_archive": (("sha","source","bytes","n"),("sha",)),
    "windows_events": (tuple("event_key channel record_id provider event_id timestamp_ns xml".split()),("event_key",)),
    "windows_batches": (("channel","query_ns","lookback_ms","n","capped"),("channel","query_ns")),
    "acoustic_captures": (tuple("schema_version first_utc_ns sha256 sample_rate sample_count gap_ns band_edges_hz stable_peaks source_bytes source_mtime_ns".split()),("schema_version","first_utc_ns")),
    "acoustic_seconds": (tuple("schema_version first_utc_ns second timestamp_ns levels_dbfs tones".split()),("schema_version","first_utc_ns","second")),
}
ETL_CAP = 512*1024**2
ACOUSTIC_GROUP = 64


def transaction(batch):
    return polls_pg.transaction(batch, specs=SPECS)


def size_admission(etl=False):
    sizes=json.loads(pg.psql("telemetry_reader",sql="""SELECT json_build_array(
       pg_database_size(current_database()),pg_total_relation_size('telemetry.events'))"""))
    if sizes[0]>=pg.DB_CAP or (etl and sizes[1]>=ETL_CAP):
        raise RuntimeError("PostgreSQL storage admission cap reached")


def deliver(batch, *, etl=False):
    if any(batch.values()):
        size_admission(etl)
        pg.psql("telemetry_ingest",data=transaction(batch).encode("utf-8"),timeout=60)


def trace_identity(folder):
    with (folder/"hardware.etl").open("rb") as f:
        raw=f.read(32*1024**2+1)
    if len(raw)>32*1024**2:
        raise ValueError("trace exceeds input bound")
    return hashlib.sha256(raw).hexdigest()


def trace_batch(folder, sha):
    from pyetwkit._core import EtlReader

    path=folder/"hardware.etl"
    a,b=json.loads((folder/"anchors.json").read_text())
    drift=abs(hw.offset(b)-hw.offset(a))
    events=EtlReader(str(path)).read_all()
    if not events or len(events)>200000:
        raise RuntimeError("trace empty or exceeds event bound; retained")
    rows,lost,buffers=hw._etl_rows(sha,events)
    if trace_identity(folder)!=sha:
        raise ValueError("trace changed during decode")
    return {
        "events":[(*r[:-1],json.loads(r[-1])) for r in rows],
        "imports":[(sha,str(path),path.stat().st_size,len(rows))],
        "capture_batches":[(sha,a["unix_ns"],b["unix_ns"],lost,buffers,"circular16MiB")],
        "trace_anchors":[(sha,a["tick_after"],b["tick_before"],hw.offset(a),drift)]
        if drift<=32000000 and b["tick_before"]>a["tick_after"] else [],
    }


def compact_trace(folder, sha):
    batch=trace_batch(folder,sha)
    rows=batch.pop("events")
    report=summarize_rows(batch["capture_batches"],[(r[0],r[5],r[6],r[3],r[-1]) for r in rows],1)
    batch["acpi_reports"]=[(sha,report["schema"],report["captures"][0])]
    return batch


def known_traces():
    return set(json.loads(pg.psql("telemetry_reader",sql="""SELECT coalesce(json_agg(sha),'[]'::json)
        FROM (SELECT sha FROM telemetry.imports UNION SELECT sha FROM telemetry.etl_archive) t""")))


def import_traces(root):
    known=known_traces()
    total=0
    for folder in sorted((root/"etl").glob("segment-*")):
        if not (folder/"anchors.json").is_file():
            continue
        sha=trace_identity(folder)
        if sha in known:
            continue
        size_admission(False)
        deliver(compact_trace(folder,sha))
        known.add(sha)
        total+=1
    print("ETL_POSTGRES",total,flush=True)
    return total


def archive_existing(root):
    """One-time catalog of committed historical ETL; never copies event rows."""
    import duckdb

    with duckdb.connect(str(root/"hardware.duckdb"),read_only=True) as c:
        rows=c.execute("SELECT sha,source,bytes,n FROM imports WHERE sha NOT IN (SELECT sha FROM capture_batches ORDER BY started_ns DESC NULLS LAST,sha LIMIT 3) ORDER BY sha").fetchall()
    if any(len(r[0])!=64 for r in rows):
        raise ValueError("invalid legacy trace identity")
    if rows:
        deliver({"etl_archive":rows})
    return len(rows)


def windows_batch(channel,providers,last):
    rows,now,lookback=hw.read_windows_batch(channel,providers,last)
    return {"windows_events":rows,"windows_batches":[(channel,now,lookback,len(rows),len(rows)>=hw.LIMIT)]}


def import_windows():
    last=json.loads(pg.psql("telemetry_reader",sql="""SELECT coalesce(json_object_agg(channel,last),'{}'::json)
        FROM (SELECT channel,max(query_ns) AS last FROM telemetry.windows_batches WHERE NOT capped GROUP BY channel) q"""))
    for channel,providers in hw.CHANNELS.items():
        batch=windows_batch(channel,providers,last.get(channel))
        deliver(batch)
        print("EVENTLOG_POSTGRES",channel,batch["windows_batches"][0][3:],flush=True)


def import_acoustic(root):
    if not (root/"acoustic-import.enabled").is_file():
        return 0,0
    known={
        (1 if v==1 else 2,t):(sha,n,m)
        for v,t,sha,n,m in json.loads(pg.psql("telemetry_reader",sql="""SELECT coalesce(json_agg(json_build_array(
          schema_version,first_utc_ns,sha256,source_bytes,source_mtime_ns)),'[]'::json) FROM telemetry.acoustic_captures"""))
    }
    batches,rejected=acoustic.pending_batches(root,known)
    for i in range(0,len(batches),ACOUSTIC_GROUP):
        group=batches[i:i+ACOUSTIC_GROUP]
        deliver({"acoustic_captures":[r for r,_ in group],"acoustic_seconds":[s for _,rows in group for s in rows]})
    print("ACOUSTIC_POSTGRES",len(batches),"rejected",rejected,flush=True)
    return len(batches),rejected


def import_remaining(root):
    errors=[]
    for operation in (lambda: import_traces(root),import_windows,lambda: import_acoustic(root)):
        try:
            operation()
        except Exception as exc:
            errors.append(exc)
            print("REMAINING_POSTGRES_DEGRADED",type(exc).__name__,flush=True)
    if errors:
        raise RuntimeError("direct source import failed; evidence retained") from errors[0]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog-legacy",action="store_true",help="Catalog committed legacy ETL identities once")
    args=parser.parse_args()
    if args.catalog_legacy:
        print("ARCHIVED_ETL",archive_existing(hw.ROOT))
    else:
        import_remaining(hw.ROOT)


if __name__=="__main__":
    main()
