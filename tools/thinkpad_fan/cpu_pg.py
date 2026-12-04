"""Direct CPU sidecar ingestion: one PostgreSQL transaction, no local DB."""
import argparse
import csv
import hashlib
import io
import json
import re
import subprocess
import time

import cpu_limits
from thermal_pg import CONTAINER, ROOT, SPECS

GROUP = 10
DB_CAP = 1024**3
FULL_SPECS = {
    "energy": (SPECS["energy"][0]+("cores","reason_union"), SPECS["energy"][1]),
    "mmio": (SPECS["mmio"][0]+("raw","unit"), SPECS["mmio"][1]),
    "cpu_batches": (("sha","segment","status","n"), ("sha",)),
}


def raw_batch(folder):
    path = folder / "cpu-limits.json"
    if not re.fullmatch(r"segment-[0-9]+", folder.name):
        raise ValueError("invalid CPU segment identity")
    with path.open("rb") as f:
        raw = f.read(1024**2+1)
    if len(raw)>1024**2:
        raise ValueError("CPU telemetry exceeds bound")
    return raw


def read_batch(folder, raw=None):
    raw = raw_batch(folder) if raw is None else raw
    sha = hashlib.sha256(raw).hexdigest()
    status, samples, mmio = cpu_limits.decode_batch(raw, sha)
    energy = [(*r[:6], json.loads(r[6]), *r[9:], json.loads(r[7]), r[8]) for r in samples]
    mmio_rows = [(*r[:7], *r[9:], *r[7:9]) for r in mmio]
    return {"energy": energy, "mmio": mmio_rows,
            "cpu_batches": [(sha, folder.name, status, len(samples))]}


def table_sql(table, rows, enrich, *, specs=FULL_SPECS):
    cols, keys = specs[table]
    target = "telemetry."+table
    stage = "stage_"+table
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    for row in rows:
        if len(row)!=len(cols):
            raise ValueError("invalid CPU row width")
        writer.writerow([json.dumps(dict(zip(cols,row)), allow_nan=False, separators=(",",":"))])
    join = " AND ".join("t."+k+"=s."+k for k in keys)
    # Historical enrichment only fills absent columns. Full comparison below
    # rolls back even these updates if any previously recorded value differs.
    update = ""
    if enrich and table in ("energy","mmio"):
        a,b = cols[-2:]
        update = (f"UPDATE {target} t SET {a}=s.{a},{b}=s.{b} FROM {stage} s "
                  f"WHERE {join} AND t.{a} IS NULL AND t.{b} IS NULL;\n")
    return (
        f"CREATE TEMP TABLE incoming_{table}(payload jsonb) ON COMMIT DROP;\n"
        f"COPY incoming_{table}(payload) FROM STDIN WITH (FORMAT CSV);\n"
        +buf.getvalue()+"\\.\n"
        +f"CREATE TEMP TABLE {stage} ON COMMIT DROP AS SELECT "
        f"(jsonb_populate_record(NULL::{target},payload)).* FROM incoming_{table};\n"
        +f"INSERT INTO {target} ({','.join(cols)}) SELECT {','.join(cols)} FROM {stage} "
        f"ON CONFLICT ({','.join(keys)}) DO NOTHING;\n"
        +update
        +f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM {stage} s LEFT JOIN {target} t ON {join} "
        f"WHERE t.{keys[0]} IS NULL OR t IS DISTINCT FROM s) "
        f"THEN RAISE EXCEPTION 'conflicting {table} evidence'; END IF; END $$;\n"
    )


def transaction(batches, *, enrich=False):
    if not 1<=len(batches)<=GROUP:
        raise ValueError("invalid CPU batch group")
    parts=["SET statement_timeout='30s'; SET lock_timeout='5s'; BEGIN;\n"]
    for table in FULL_SPECS:
        rows=[row for batch in batches for row in batch[table]]
        if rows:
            parts.append(table_sql(table, rows, enrich))
    parts.append("COMMIT;\n")
    return "".join(parts)


def psql(role, *, sql=None, data=None, timeout=30):
    args=["docker","exec","-i",CONTAINER,"psql","-X","-q","-U",role,
          "-d","thermal","-v","ON_ERROR_STOP=1","-At"]
    if sql is not None:
        args+=["-c",sql]
    return subprocess.run(args,input=data,capture_output=True,check=True,timeout=timeout,
                          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)).stdout


def known_batches():
    raw=psql("telemetry_reader",sql="SELECT json_build_object('bytes',pg_database_size(current_database()),"
             "'batches',coalesce((SELECT json_object_agg(segment,sha) FROM telemetry.cpu_batches),'{}'::json))")
    data=json.loads(raw)
    if data["bytes"]>=DB_CAP:
        raise RuntimeError("PostgreSQL storage admission cap reached")
    return data["batches"]


def execute(batches, *, enrich=False):
    psql("postgres" if enrich else "telemetry_ingest",
         data=transaction(batches,enrich=enrich).encode("utf-8"))


def import_completed(root, *, enrich=False):
    known=known_batches()
    pending=[]
    total=0
    start=time.monotonic()
    for folder in sorted((root/"etl").glob("segment-*")):
        if not (folder/"anchors.json").is_file() or not (folder/"cpu-limits.json").is_file():
            continue
        raw=raw_batch(folder)
        sha=hashlib.sha256(raw).hexdigest()
        if folder.name in known:
            if known[folder.name]!=sha:
                raise ValueError("conflicting CPU batch")
            continue
        pending.append(read_batch(folder,raw))
        if len(pending)==GROUP:
            execute(pending,enrich=enrich)
            total+=len(pending)
            pending=[]
    if pending:
        execute(pending,enrich=enrich)
        total+=len(pending)
    print("CPU_POSTGRES",json.dumps({"new_batches":total,"elapsed_seconds":time.monotonic()-start}),flush=True)
    return total


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enrich-history",action="store_true",help="One-time owner migration of existing projected rows")
    args=parser.parse_args()
    import_completed(ROOT,enrich=args.enrich_history)


if __name__=="__main__":
    main()
