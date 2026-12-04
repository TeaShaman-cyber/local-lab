"""Direct log ingestion; immutable run prefixes and append-only Smart links."""
import argparse
import hashlib
import json
import time

import cpu_pg
import hardware_warehouse as hw
import r17_row_events as r17
from smart_events import parse_smart
from thermal_pg import SPECS

SPECS_POLL = {
    "polls": SPECS["polls"],
    "smart_records": (("run_id","byte_offset","tick","kind","payload","parse_status","line_sha256"),("run_id","byte_offset")),
    "smart_links": (("run_id","byte_offset","seq"),("run_id","byte_offset")),
    "poll_receipts": (("sha","run_id","bytes","n","last_seq"),("sha",)),
    "r17_rows": (tuple(r17.COLUMNS.split(",")),("sha",)),
    "r17_log_positions": (("sha","line_sha"),("sha",)),
}
MAX_PAYLOAD = 64*1024**2


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def complete_prefix(raw):
    return raw[:raw.rfind(b"\n")+1]


def verify_prefix(chunk, rows, prior):
    if prior is None:
        return 0, 0
    sha, size, count, last = prior
    if size>len(chunk) or digest(chunk[:size])!=sha or count>len(rows) or count<1 or rows[count-1][0]!=last:
        raise ValueError("conflicting poll prefix")
    return size,last


def poll_batch(chunk, source, rows, appended, known):
    run=hw.poll_run_id(source,chunk,rows,appended)
    size,last=verify_prefix(chunk,rows,known.get(run))
    if size==len(chunk):
        return None
    wall=dict(hw.poll_wall_times(chunk))
    smart=parse_smart(chunk,[dict(zip(hw.FIELDS,row)) for row in rows])
    return {
        "polls":[(run,row[0],wall[row[0]],*row[1:]) for row in rows if row[0]>last],
        "smart_records":[(run,*row[:3],*row[4:]) for row in smart if row[0]>=size],
        "smart_links":[(run,row[0],row[3]) for row in smart if row[3] is not None and row[3]>last],
        "poll_receipts":[(digest(chunk),run,len(chunk),len(rows),rows[-1][0])],
    }


def poll_batches(raw, source, known):
    segments=[(complete_prefix(chunk),hw.parse_polls(chunk)) for chunk in hw.split_poll_runs(raw)]
    if not segments or any(not rows for _,rows in segments):
        raise ValueError("no complete poll runs")
    result=[]
    for i,(chunk,rows) in enumerate(segments):
        batch=poll_batch(chunk,source,rows,i>0,known)
        if batch is not None:
            result.append(batch)
    return result


def r17_batch(raw, source, spool):
    rows,positions=[],[]
    for line,generation,position in r17._integrated_lines(raw):
        record,sha,line_sha,wall_ok=r17.integrated_identity(line,source,generation,position)
        rows.append(r17.record_row(record,sha,wall_ok))
        positions.append((sha,line_sha))
    for path in sorted(spool.glob("*.json")):
        with path.open("rb") as f:
            record=f.read(r17.MAX_RECORD+1)
        if len(record)>r17.MAX_RECORD or path.stem!=digest(record):
            raise ValueError("invalid row evidence digest or size")
        rows.append(r17.record_row(record,path.stem))
    return {"r17_rows":rows,"r17_log_positions":positions}


def transaction(batch, *, specs=SPECS_POLL):
    parts=["SET statement_timeout='30s'; SET lock_timeout='5s'; BEGIN;\n"]
    for table,rows in batch.items():
        if rows:
            parts.append(cpu_pg.table_sql(table,rows,False,specs=specs))
    parts.append("COMMIT;\n")
    sql="".join(parts)
    if len(sql.encode("utf-8"))>MAX_PAYLOAD:
        raise ValueError("poll transaction exceeds byte bound")
    return sql


def known_receipts():
    raw=cpu_pg.psql("telemetry_reader",sql="""SELECT json_build_object('bytes',pg_database_size(current_database()),
        'runs',coalesce((SELECT json_object_agg(run_id,json_build_array(sha,bytes,n,last_seq))
        FROM (SELECT DISTINCT ON (run_id) * FROM telemetry.poll_receipts ORDER BY run_id,bytes DESC) q),'{}'::json))""")
    data=json.loads(raw)
    if data["bytes"]>=cpu_pg.DB_CAP:
        raise RuntimeError("PostgreSQL storage admission cap reached")
    return data["runs"]


def deliver(batch):
    if any(batch.values()):
        cpu_pg.psql("telemetry_ingest",data=transaction(batch).encode("utf-8"),timeout=60)


def import_log(root, source):
    started=time.monotonic()
    known=known_receipts()
    raw=hw._read_poll_snapshot(source)
    # Independent R17 evidence survives absence of ordinary full polls.
    direct_r17=r17_batch(raw,source,root/"r17-row-spool")
    deliver(direct_r17)
    if not any(hw.parse_polls(chunk) for chunk in hw.split_poll_runs(raw)) and direct_r17["r17_rows"]:
        return
    batches=poll_batches(raw,source,known)
    total=0
    for batch in batches:
        deliver(batch)
        total+=len(batch["polls"])
    print("POLLS_POSTGRES",json.dumps({"new_polls":total,"changed_runs":len(batches),
          "r17_rows":len(direct_r17["r17_rows"]),"elapsed_seconds":time.monotonic()-started}),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    import_log(hw.ROOT,hw.SOURCE)


if __name__=="__main__":
    main()
