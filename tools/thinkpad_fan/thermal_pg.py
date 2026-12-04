"""Bounded local thermal telemetry mirror into the isolated PostgreSQL service."""
import argparse
import csv
import hashlib
import io
import json
import re
import sqlite3
import subprocess
import time
from pathlib import Path

CONTAINER = "theseus-thermal-postgres"
ROOT = Path("D:/theseus-hardware")
LIMIT = 10000
MAX_ROWS = 120000
SPECS = {
    "esif": (("capture", "seq", "start_ms", "end_ms", "source_time_ms",
              "esif_status", "thm0_status", *(f"d{i}" for i in range(8)), "thm0_dk"),
             ("capture", "seq")),
    "polls": (tuple(("run_id seq wall_ns ok dispatch begin_ms end_ms handler now epoch poll_epoch "
                     "ordered mode level ack ec_max ta ra tb rb rpm_a lo_a hi_a rpm_b lo_b hi_b "
                     "cpu_valid cpu_time package hottest command_ok post_level post_pending").split()),
              ("run_id", "seq")),
    "energy": (tuple(("batch_sha sample_index start_ns end_ns start_tick end_tick package "
                      "pl1_active pl2_active thermal_active prochot_active pl1_w pl2_w "
                      "pl1_enabled pl2_enabled").split()), ("batch_sha", "sample_index")),
    "mmio": (tuple(("batch_sha sample_index status start_ns end_ns start_tick end_tick "
                    "pl1_w pl2_w pl1_enabled pl2_enabled locked").split()), ("batch_sha", "sample_index")),
}


def batch_sql(table, rows):
    if table not in SPECS or not 1 <= len(rows) <= LIMIT:
        raise ValueError("invalid table or batch size")
    columns, keys = SPECS[table]
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    for row in rows:
        if len(row) != len(columns):
            raise ValueError("invalid row width")
        writer.writerow([json.dumps(dict(zip(columns, row)), allow_nan=False, separators=(",", ":"))])
    target = "telemetry." + table
    key_list = ", ".join(keys)
    join = " AND ".join("t."+k+" = s."+k for k in keys)
    return (
        "SET statement_timeout='30s'; SET lock_timeout='5s';\nBEGIN;\n"
        "CREATE TEMP TABLE incoming (payload jsonb) ON COMMIT DROP;\n"
        "COPY incoming (payload) FROM STDIN WITH (FORMAT CSV);\n"
        + out.getvalue() + "\\.\n"
        + f"CREATE TEMP TABLE staged ON COMMIT DROP AS SELECT (jsonb_populate_record(NULL::{target},payload)).* FROM incoming;\n"
        + f"INSERT INTO {target} SELECT * FROM staged ON CONFLICT ({key_list}) DO NOTHING;\n"
        + f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM staged s LEFT JOIN {target} t ON {join} "
        + f"WHERE t.{keys[0]} IS NULL OR t IS DISTINCT FROM s) "
        + "THEN RAISE EXCEPTION 'conflicting telemetry evidence'; END IF; END $$;\nCOMMIT;\n"
    )


def send(table, rows, *, deadline=None):
    for i in range(0, len(rows), LIMIT):
        data = batch_sql(table, rows[i:i+LIMIT]).encode("utf-8")
        timeout = 60 if deadline is None else min(60, deadline-time.monotonic())
        if timeout <= 0:
            raise TimeoutError("mirror deadline reached")
        subprocess.run(["docker", "exec", "-i", CONTAINER, "psql", "-X", "-q",
                        "-U", "telemetry_ingest", "-d", "thermal", "-v", "ON_ERROR_STOP=1"],
                       input=data, timeout=timeout, check=True, capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    print(table, len(rows), "rows replayed", flush=True)


def read_esif(root, cutoff_ns):
    path = root / "esif-observations/observations.sqlite"
    cols, _ = SPECS["esif"]
    with sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=2) as db:
        rows = db.execute("SELECT "+",".join(cols)+" FROM observations WHERE start_ms>=? "
                          "ORDER BY start_ms,capture,seq LIMIT ?", (cutoff_ns//1000000, MAX_ROWS+1)).fetchall()
    return bounded(rows)


def bounded(rows):
    if len(rows) > MAX_ROWS:
        raise ValueError("source exceeds bounded import size")
    return rows


def snapshot_tables(root):
    base = root / "analysis"
    ptr = json.loads((base/"latest.json").read_text())
    name = ptr["generation"]
    if ptr["schema"] != 1 or not re.fullmatch(r"generation-[1-9][0-9]*", name):
        raise ValueError("invalid snapshot pointer")
    folder = base / name
    manifest = json.loads((folder/"manifest.json").read_text())
    if manifest["schema"] != 1 or manifest["generation"] != name:
        raise ValueError("snapshot manifest mismatch")
    return name, folder, manifest["tables"]


def read_snapshot(root, cutoff_ns):
    import duckdb
    name, folder, manifest = snapshot_tables(root)
    with duckdb.connect(config={"threads": 2, "memory_limit": "512MB"}) as c:
        for table in ("polls", "poll_wall_times", "cpu_limit_samples", "cpu_mmio_limits"):
            path = folder / (table+".parquet")
            meta = manifest[table]
            with path.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != meta["sha256"]:
                    raise ValueError("snapshot checksum mismatch")
            if path.stat().st_size != meta["bytes"]:
                raise ValueError("snapshot size mismatch")
            c.read_parquet(str(path)).create_view(table)
            if c.execute(f"SELECT count(*) FROM {table}").fetchone()[0] != meta["rows"]:
                raise ValueError("snapshot count mismatch")
        data = read_warehouse(c, cutoff_ns)
    print("SOURCE", name, flush=True)
    return data


def read_warehouse(c, cutoff_ns):
    """Materialize bounded committed numeric rows before closing the writer."""
    cols, _ = SPECS["polls"]
    polls = bounded(c.execute("SELECT "+",".join("w.wall_ns" if k=="wall_ns" else "p."+k for k in cols)
                              +" FROM polls p JOIN poll_wall_times w USING(run_id,seq) "
                               "WHERE w.wall_ns>=? ORDER BY w.wall_ns,p.run_id,p.seq LIMIT ?",
                              [cutoff_ns, MAX_ROWS+1]).fetchall())
    cols, _ = SPECS["energy"]
    energy = bounded(c.execute("SELECT "+",".join(cols)+" FROM cpu_limit_samples WHERE end_ns>=? "
                               "ORDER BY end_ns,batch_sha,sample_index LIMIT ?", [cutoff_ns, MAX_ROWS+1]).fetchall())
    ix = cols.index("package")
    energy = [tuple(json.loads(x) if i==ix and isinstance(x,str) else x for i,x in enumerate(row)) for row in energy]
    cols, _ = SPECS["mmio"]
    mmio = bounded(c.execute("SELECT "+",".join(cols)+" FROM cpu_mmio_limits WHERE end_ns>=? "
                             "ORDER BY end_ns,batch_sha,sample_index LIMIT ?", [cutoff_ns, MAX_ROWS+1]).fetchall())
    return {"polls": polls, "energy": energy, "mmio": mmio}


def mirror_source(root, data, cutoff_ns, table, deadline):
    try:
        rows = read_esif(root, cutoff_ns) if table == "esif" else data[table]
        if not rows:
            return {"result": "EMPTY", "rows": 0, "last_source_ns": None}
        field = {"esif": "end_ms", "polls": "wall_ns", "energy": "end_ns", "mmio": "end_ns"}[table]
        ix = SPECS[table][0].index(field)
        source_ns = max(row[ix] for row in rows) * (1000000 if table == "esif" else 1)
        send(table, rows, deadline=deadline)
        age_ns = time.time_ns() - source_ns
        limit_ns = (120 if table == "esif" else 900) * 10**9
        if age_ns < 0:
            freshness = "FUTURE"
        elif age_ns > limit_ns:
            freshness = "STALE"
        else:
            freshness = "FRESH"
        return {"result": "OK", "rows": len(rows), "last_source_ns": source_ns,
                "age_ns": age_ns, "freshness": freshness}
    except Exception as exc:
        return {"result": "FAILED", "error_type": type(exc).__name__}


def mirror_committed(root, data, cutoff_ns):
    """Report independently committed sources; never turn mirror failure into acquisition failure."""
    status = {"started_ns": time.time_ns(), "cutoff_ns": cutoff_ns, "tables": {}}
    deadline = time.monotonic() + 45
    for table in SPECS:
        status["tables"][table] = mirror_source(root, data, cutoff_ns, table, deadline)
    status["ended_ns"] = time.time_ns()
    status["result"] = "OK" if all(e["result"] == "OK" and e["freshness"] == "FRESH" for e in status["tables"].values()) else "DEGRADED"
    temp = root / ("thermal-mirror-"+str(time.time_ns())+".tmp")
    temp.write_text(json.dumps(status), encoding="utf-8")
    temp.replace(root / "thermal-mirror-last.json")
    print("THERMAL_MIRROR", status["result"], flush=True)
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--hours", type=int, choices=range(1,25), default=24)
    parser.add_argument("--esif-only", action="store_true")
    args = parser.parse_args()
    cutoff = time.time_ns()-args.hours*3600*10**9
    data = {"esif": read_esif(args.root, cutoff)}
    if not args.esif_only:
        data.update(read_snapshot(args.root, cutoff))
    for table, rows in data.items():
        send(table, rows)


if __name__ == "__main__":
    main()
