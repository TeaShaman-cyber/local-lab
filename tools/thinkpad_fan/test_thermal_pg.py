import csv
import io
import json

import pytest
from thermal_pg import SPECS, batch_sql


def test_batch_sql_preserves_nulls_and_uses_static_copy():
    columns, keys = SPECS["esif"]
    row = ["a"*32, 0, 1000, 1010, None, "ok", "ok", *range(8), 3352]
    script = batch_sql("esif", [row])
    assert "BEGIN;" in script and "COMMIT;" in script
    assert "ON CONFLICT" in script and "IS DISTINCT FROM" in script
    assert "COPY incoming (payload) FROM STDIN" in script
    data = script.split("FROM STDIN WITH (FORMAT CSV);\n", 1)[1].split("\n\\.\n",1)[0]
    assert json.loads(next(csv.reader(io.StringIO(data)))[0]) == dict(zip(columns, row))
    assert keys == ("capture", "seq")


def test_unknown_table_or_malformed_batch_rejected():
    with pytest.raises(ValueError):
        batch_sql("unknown", [])
    with pytest.raises(ValueError):
        batch_sql("esif", [[1]])
    with pytest.raises(ValueError):
        batch_sql("esif", [])


def test_batch_limit_and_nonfinite_data_rejected():
    columns, _ = SPECS["esif"]
    row = [None] * len(columns)
    with pytest.raises(ValueError):
        batch_sql("esif", [row] * 10001)
    row[1] = float("nan")
    with pytest.raises(ValueError):
        batch_sql("esif", [row])


def test_esif_source_is_bounded_and_preserves_nulls(tmp_path, monkeypatch):
    import sqlite3

    import thermal_pg
    from esif_store import SCHEMA

    folder = tmp_path / "esif-observations"
    folder.mkdir()
    with sqlite3.connect(folder / "observations.sqlite") as db:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO observations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   ("a", 0, 1000, 1010, None, "ok", "ok", *range(8), 3352))
        db.execute("INSERT INTO observations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   ("b", 0, 2000, 2010, None, "unavailable", "unavailable", *([None]*9)))
    rows = thermal_pg.read_esif(tmp_path, 2000*1000000)
    assert rows == [("b", 0, 2000, 2010, None, "unavailable", "unavailable", *([None]*9))]
    monkeypatch.setattr(thermal_pg, "MAX_ROWS", 1)
    with pytest.raises(ValueError, match="bounded"):
        thermal_pg.read_esif(tmp_path, 0)


def test_send_batches_and_empty_source(monkeypatch):
    import subprocess

    import thermal_pg

    calls = []
    def run(args, **kw):
        calls.append((args, kw))
        return subprocess.CompletedProcess(args, 0)
    monkeypatch.setattr(thermal_pg.subprocess, "run", run)
    monkeypatch.setattr(thermal_pg, "LIMIT", 1)
    row = ["a", 0, 1000, 1010, None, "ok", "ok", *range(8), 3352]
    thermal_pg.send("esif", [row, row])
    thermal_pg.send("esif", [])
    assert len(calls) == 2
    assert all(c[1]["check"] and c[1]["timeout"] == 60 and b"COMMIT;" in c[1]["input"] for c in calls)
    assert all("telemetry_ingest" in c[0] for c in calls)


def test_snapshot_pointer_and_manifest_validation(tmp_path):
    import thermal_pg

    base = tmp_path / "analysis"
    base.mkdir()
    pointer = base / "latest.json"
    pointer.write_text(json.dumps({"schema":1,"generation":"../bad"}))
    with pytest.raises(ValueError, match="pointer"):
        thermal_pg.snapshot_tables(tmp_path)
    name = "generation-123"
    pointer.write_text(json.dumps({"schema":1,"generation":name}))
    folder = base / name
    folder.mkdir()
    path = folder / "manifest.json"
    path.write_text(json.dumps({"schema":1,"generation":"generation-124","tables":{}}))
    with pytest.raises(ValueError, match="manifest"):
        thermal_pg.snapshot_tables(tmp_path)
    path.write_text(json.dumps({"schema":1,"generation":name,"tables":{}}))
    assert thermal_pg.snapshot_tables(tmp_path) == (name, folder, {})


def test_snapshot_read_and_integrity(tmp_path):
    import hashlib

    import duckdb
    import thermal_pg

    base = tmp_path / "analysis"
    folder = base / "generation-123"
    folder.mkdir(parents=True)
    (base/"latest.json").write_text(json.dumps({"schema":1,"generation":folder.name}))
    manifest = {"schema":1,"generation":folder.name,"tables":{}}
    with duckdb.connect() as c:
        specs = {
            "polls": (tuple(k for k in SPECS["polls"][0] if k != "wall_ns"), "run_id"),
            "poll_wall_times": (("run_id", "seq", "wall_ns"), "run_id"),
            "cpu_limit_samples": (SPECS["energy"][0], "batch_sha"),
            "cpu_mmio_limits": (SPECS["mmio"][0], "batch_sha"),
        }
        for table, (cols, key) in specs.items():
            types = {key:"VARCHAR", "package":"VARCHAR" if table=="cpu_limit_samples" else "BIGINT", "status":"VARCHAR"}
            c.execute("CREATE TABLE "+table+" ("+",".join(k+" "+types.get(k,"BIGINT") for k in cols)+")")
            row = ["a" if k==key else "[1,2,3]" if k=="package" and table=="cpu_limit_samples" else "ok" if k=="status" else 1000 for k in cols]
            c.execute("INSERT INTO "+table+" VALUES ("+",".join("?" for _ in row)+")",row)
            path = folder/(table+".parquet")
            c.execute("COPY "+table+" TO '"+str(path).replace("'","''")+"' (FORMAT PARQUET)")
            manifest["tables"][table]={"sha256":hashlib.sha256(path.read_bytes()).hexdigest(),"bytes":path.stat().st_size,"rows":1}
    path = folder/"manifest.json"
    path.write_text(json.dumps(manifest))
    result = thermal_pg.read_snapshot(tmp_path, 1000)
    assert all(len(v)==1 for v in result.values())
    assert result["energy"][0][SPECS["energy"][0].index("package")] == [1,2,3]
    assert all(not v for v in thermal_pg.read_snapshot(tmp_path, 1001).values())
    manifest["tables"]["polls"]["rows"] = 2
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="count"):
        thermal_pg.read_snapshot(tmp_path, 0)
    manifest["tables"]["polls"]["rows"] = 1
    manifest["tables"]["polls"]["bytes"] = 0
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="size"):
        thermal_pg.read_snapshot(tmp_path, 0)
    manifest["tables"]["polls"]["sha256"] = "0"*64
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="checksum"):
        thermal_pg.read_snapshot(tmp_path, 0)


@pytest.mark.parametrize("esif_only", [True, False])
def test_main_keeps_sources_separate(tmp_path, monkeypatch, esif_only):
    import sys

    import thermal_pg

    args = ["thermal_pg.py", "--root", str(tmp_path), "--hours", "1"]
    monkeypatch.setattr(sys,"argv",args+["--esif-only"] if esif_only else args)
    monkeypatch.setattr(thermal_pg,"read_esif",lambda root, cutoff: [("esif",)])
    monkeypatch.setattr(thermal_pg,"read_snapshot",lambda root, cutoff: {"polls":[("polls",)]})
    calls=[]
    monkeypatch.setattr(thermal_pg,"send",lambda table, rows:calls.append((table,rows)))
    thermal_pg.main()
    assert calls == [("esif",[("esif",)])] + ([] if esif_only else [("polls",[("polls",)])])


def test_mirror_failure_is_recorded_without_losing_other_sources(tmp_path, monkeypatch):
    import thermal_pg

    monkeypatch.setattr(thermal_pg, "read_esif", lambda root, cutoff: [])
    calls = []
    def send(table, rows, **kwargs):
        calls.append(table)
        if table == "polls":
            raise RuntimeError("unavailable")
    monkeypatch.setattr(thermal_pg, "send", send)
    thermal_pg.mirror_committed(tmp_path, {"polls": [], "energy": [], "mmio": []}, 0)
    status = json.loads((tmp_path/"thermal-mirror-last.json").read_text())
    assert status["result"] == "DEGRADED"
    assert status["tables"]["polls"]["result"] == "EMPTY"
    assert status["tables"]["energy"]["result"] == "EMPTY"
    assert calls == []  # Empty inputs must not issue SQL writes.


def test_mirror_receipt_preserves_source_time_and_independent_failure(tmp_path, monkeypatch):
    import thermal_pg

    row = ["a", 0, 1000, 1010, None, "ok", "ok", *range(8), 3352]
    monkeypatch.setattr(thermal_pg, "read_esif", lambda root, cutoff: [row])
    monkeypatch.setattr(thermal_pg, "send", lambda table, rows, **kwargs: None)
    poll = [None] * len(SPECS["polls"][0])
    poll[SPECS["polls"][0].index("wall_ns")] = 1100000000
    thermal_pg.mirror_committed(tmp_path, {"polls": [poll], "energy": [], "mmio": []}, 0)
    status = json.loads((tmp_path/"thermal-mirror-last.json").read_text())
    assert status["tables"]["esif"]["last_source_ns"] == 1010000000
    assert status["tables"]["polls"]["last_source_ns"] == 1100000000
    assert status["tables"]["polls"]["result"] == "OK"
    assert status["result"] == "DEGRADED"


def test_mirror_send_failure_keeps_successful_sources(tmp_path, monkeypatch):
    import thermal_pg

    monkeypatch.setattr(thermal_pg, "read_esif", lambda root, cutoff: [])
    poll = [None] * len(SPECS["polls"][0])
    poll[SPECS["polls"][0].index("wall_ns")] = 1100000000
    energy = [None] * len(SPECS["energy"][0])
    energy[SPECS["energy"][0].index("end_ns")] = 1200000000
    def send(table, rows, **kwargs):
        if table == "polls":
            raise RuntimeError("unavailable")
    monkeypatch.setattr(thermal_pg, "send", send)
    thermal_pg.mirror_committed(tmp_path, {"polls": [poll], "energy": [energy], "mmio": []}, 0)
    status = json.loads((tmp_path/"thermal-mirror-last.json").read_text())
    assert status["tables"]["polls"]["result"] == "FAILED"
    assert status["tables"]["energy"]["result"] == "OK"


def test_warehouse_mirror_runs_only_after_connection_closed(tmp_path, monkeypatch):
    import hardware_warehouse as hw
    import r17_row_events
    import thermal_pg

    state = {"open": False, "calls": []}

    class Connection:
        def __enter__(self):
            state["open"] = True
            return self

        def __exit__(self, *exc):
            state["open"] = False

        def execute(self, sql):
            state["calls"].append(sql)
            return self

        def fetchone(self):
            return (0, 0, 0)

    monkeypatch.setattr(hw, "connect", lambda root: Connection())
    monkeypatch.setattr(hw, "check_room", lambda root: None)
    monkeypatch.setattr(hw, "init", lambda conn: None)
    monkeypatch.setattr(hw, "import_windows", lambda conn: None)
    monkeypatch.setattr(hw, "import_polls", lambda conn, source: None)
    monkeypatch.setattr(r17_row_events, "import_rows", lambda conn, root: None)

    def stage(conn, cutoff):
        assert state["open"]
        assert "checkpoint" in state["calls"]
        state["calls"].append("stage")
        return {"polls": []}

    def mirror(root, data, cutoff):
        assert not state["open"]
        assert data == {"polls": []}
        state["calls"].append("mirror")

    monkeypatch.setattr(thermal_pg, "read_warehouse", stage)
    monkeypatch.setattr(thermal_pg, "mirror_committed", mirror)
    hw.main(["--import-only"], root=tmp_path)
    assert "stage" not in state["calls"] and "mirror" not in state["calls"]
    hw.main(["--import-only", "--mirror-thermal"], root=tmp_path)
    assert state["calls"][-2:] == ["stage", "mirror"]

def test_send_honors_shared_deadline(monkeypatch):
    import subprocess

    import thermal_pg

    calls = []
    def run(args, **kw):
        calls.append(kw["timeout"])
        return subprocess.CompletedProcess(args, 0)
    monkeypatch.setattr(thermal_pg.subprocess, "run", run)
    monkeypatch.setattr(thermal_pg.time, "monotonic", lambda: 10.0)
    row = ["a", 0, 1000, 1010, None, "ok", "ok", *range(8), 3352]
    thermal_pg.send("esif", [row], deadline=13.0)
    assert calls == [3.0]
    with pytest.raises(TimeoutError):
        thermal_pg.send("esif", [row], deadline=10.0)
    assert calls == [3.0]
