"""Bounded on-demand analysis of live PostgreSQL and read-only legacy telemetry."""
import argparse
import json
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import cpu_pg as pg
from thermal_pg import SPECS as BASE

SPECS = {**BASE, **{k: pg.FULL_SPECS[k] for k in ("energy", "mmio")}}
MAX_ROWS = 120000
MAX_BYTES = 64*1024**2
MAX_WINDOW = 24*3600*10**9
CLOCKS = {"esif":"start_ms", "polls":"wall_ns", "energy":"end_ns", "mmio":"coalesce(m.end_ns,e.end_ns)"}


def validate_window(start, end):
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= 2**63-1 or end-start > MAX_WINDOW:
        raise ValueError("select a positive UTC interval of at most 24 hours")


def query_source(name, start, end, *, legacy=False):
    cols, keys = SPECS[name]
    if name == "mmio":
        source = ("cpu_mmio_limits m LEFT JOIN cpu_limit_samples e" if legacy else
                  "telemetry.mmio m LEFT JOIN telemetry.energy e") + " USING(batch_sha,sample_index)"
        fields = ",".join("m."+k for k in cols)
        order = ",".join("m."+k for k in keys)
    elif legacy and name == "polls":
        source = "polls p JOIN poll_wall_times w USING(run_id,seq)"
        fields = ",".join("w.wall_ns" if k=="wall_ns" else "p."+k for k in cols)
        order = "p.run_id,p.seq"
    else:
        source = "cpu_limit_samples" if legacy else "telemetry."+name
        fields = ",".join(cols)
        order = ",".join(keys)
    clock = CLOCKS[name]
    if name == "esif":
        # Integer millisecond timestamp in half-open nanosecond interval.
        start,end = (start+999999)//1000000,(end+999999)//1000000
    return (f"SELECT {fields} FROM {source} WHERE {clock}>={start} AND {clock}<{end} "
            f"ORDER BY {clock},{order} LIMIT {MAX_ROWS+1}")


def bounded(rows):
    if len(rows)>MAX_ROWS:
        raise ValueError("analysis source row bound exceeded")
    return rows


def read_postgres(start, end):
    validate_window(start,end)
    parts=[]
    for name in SPECS:
        cols,_=SPECS[name]
        query=query_source(name,start,end)
        parts.append(f"'{name}',coalesce((SELECT json_agg(json_build_array({','.join(cols)})) FROM ({query}) q),'[]'::json)")
    raw=pg.psql("telemetry_reader",sql="SELECT json_build_object("+",".join(parts)+")",timeout=60)
    if len(raw)>MAX_BYTES:
        raise ValueError("analysis byte bound exceeded")
    return {name:bounded(rows) for name,rows in json.loads(raw).items()}


def read_legacy(root, start, end):
    import duckdb

    validate_window(start,end)
    result={"esif":[]}
    with duckdb.connect(str(root/"hardware.duckdb"),read_only=True,config={"threads":2,"memory_limit":"512MB"}) as c:
        for name in ("polls","energy","mmio"):
            cols,_=SPECS[name]
            rows=bounded(c.execute(query_source(name,start,end,legacy=True)).fetchall())
            result[name]=[tuple(json.loads(x) if name=="energy" and k in ("package","cores") and isinstance(x,str) else x
                                for k,x in zip(cols,row)) for row in rows]
    return result


def merge_rows(name, old, new):
    cols,keys=SPECS[name]
    indices=[cols.index(k) for k in keys]
    merged={}
    for origin,rows in (("legacy",old),("postgres",new)):
        seen=set()
        for row in rows:
            row=tuple(row)
            key=tuple(row[i] for i in indices)
            if key in seen:
                raise ValueError("duplicate key within "+origin+" "+name)
            seen.add(key)
            prior=merged.get(key)
            if prior is not None and prior[:-1]!=row:
                raise ValueError("conflicting historical overlap in "+name)
            merged[key]=(*row,"both" if prior is not None else origin)
    return list(merged.values())


def column_type(name, col):
    if col in ("run_id","batch_sha","capture","status","esif_status","thm0_status","origin"):
        return "VARCHAR"
    if name=="energy" and col in ("package","cores"):
        return "JSON"
    if col in ("reason_union","raw","unit"):
        return "UBIGINT"
    if col in ("pl1_w","pl2_w"):
        return "DOUBLE"
    if col.endswith(("_active","_enabled")) or col=="locked":
        return "BOOLEAN"
    return "BIGINT"


def materialize(c, folder, name, rows):
    cols=(*SPECS[name][0],"origin")
    schema=", ".join(f"'{k}':'{column_type(name,k)}'" for k in cols)
    path=folder/(name+".jsonl")
    with path.open("w",encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(dict(zip(cols,row,strict=True)),allow_nan=False,separators=(",",":"))+"\n")
    if path.stat().st_size>MAX_BYTES:
        raise ValueError("analysis materialization byte bound exceeded")
    if not rows:
        c.execute(f"CREATE TEMP TABLE {name} ("+",".join(k+" "+column_type(name,k) for k in cols)+")")
    else:
        c.execute(f"CREATE TEMP TABLE {name} AS SELECT * FROM read_json(?,columns={{{schema}}},format='newline_delimited')",[str(path)])


@contextmanager
def open_analysis(root, start, end):
    """No persistent analytical DB; source snapshot times are not simultaneous."""
    import duckdb

    live=read_postgres(start,end)
    old=read_legacy(root,start,end)
    with duckdb.connect(config={"threads":2,"memory_limit":"512MB"}) as c:
        with tempfile.TemporaryDirectory(prefix="thermal-analysis-") as temp:
            for name in SPECS:
                materialize(c,Path(temp),name,merge_rows(name,old[name],live[name]))
        c.execute(Path(__file__).with_name("hardware_quality.sql").read_text())
        yield c


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hours",type=int,choices=range(1,25),default=1)
    args=parser.parse_args()
    end=time.time_ns()
    from thermal_pg import ROOT
    with open_analysis(ROOT,end-args.hours*3600*10**9,end) as c:
        for name in SPECS:
            print(name,c.execute(f"SELECT origin,count(*) FROM {name} GROUP BY origin ORDER BY origin").fetchall())
        print("tach_quality",c.execute("SELECT tach_quality,count(*) FROM poll_tach_quality GROUP BY tach_quality").fetchall())


if __name__=="__main__":
    main()
