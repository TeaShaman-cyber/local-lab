import hashlib
import json
from unittest.mock import Mock

import cpu_pg
import hardware_warehouse as hw
import pytest
from cpu_limits import make_sample


def sample():
    return make_sample(1000000000,1001000000,1000,1001,
                       [3,120,123,0], [[i,0,0,0,0,0] for i in range(8)])


def sidecar(root, status="ok"):
    folder=root/"etl"/"segment-123"
    folder.mkdir(parents=True)
    (folder/"anchors.json").touch()
    raw=json.dumps({"schema":1,"status":status,"samples":[sample()] if status=="ok" else []}).encode()
    (folder/"cpu-limits.json").write_bytes(raw)
    return folder,raw


def test_full_fields_and_unavailable_receipt(tmp_path):
    folder,raw=sidecar(tmp_path)
    batch=cpu_pg.read_batch(folder)
    assert batch["cpu_batches"] == [(hashlib.sha256(raw).hexdigest(),folder.name,"ok",1)]
    energy=batch["energy"][0]
    assert energy[6]==[3,120,123,0]
    assert len(energy[-2])==8 and energy[-1]==0
    assert batch["mmio"]==[]
    (folder/"cpu-limits.json").write_text(json.dumps({"schema":1,"status":"unavailable","samples":[]}))
    assert cpu_pg.read_batch(folder)["cpu_batches"][0][2:]==("unavailable",0)


def test_atomic_sql_includes_receipt_and_full_fields(tmp_path):
    folder,_=sidecar(tmp_path)
    sql=cpu_pg.transaction([cpu_pg.read_batch(folder)])
    assert sql.count("BEGIN;")==1 and sql.count("COMMIT;")==1
    assert "telemetry.cpu_batches" in sql and "telemetry.energy" in sql
    assert "cores" in sql and "reason_union" in sql
    assert "UPDATE telemetry.energy" not in sql


def test_known_batch_conflict_rejected_without_write(tmp_path, monkeypatch):
    folder,raw=sidecar(tmp_path)
    monkeypatch.setattr(cpu_pg,"known_batches",lambda:{folder.name:hashlib.sha256(raw).hexdigest()})
    send=Mock()
    monkeypatch.setattr(cpu_pg,"execute",send)
    cpu_pg.import_completed(tmp_path)
    send.assert_not_called()
    (folder/"cpu-limits.json").write_bytes(raw+b" ")
    with pytest.raises(ValueError,match="conflicting"):
        cpu_pg.import_completed(tmp_path)
    send.assert_not_called()


def test_legacy_cpu_import_disabled_only_in_direct_mode(tmp_path,monkeypatch):
    import cpu_limits
    sidecar(tmp_path)
    monkeypatch.setattr(hw,"import_trace",Mock())
    old=Mock()
    monkeypatch.setattr(cpu_limits,"try_import_cpu_limits",old)
    hw.import_completed_segments(Mock(),tmp_path,cpu_postgres=True)
    old.assert_not_called()


def test_import_groups_and_retry(tmp_path, monkeypatch):
    folder, raw = sidecar(tmp_path)
    for i in range(124, 147):
        dest=folder.parent/("segment-"+str(i))
        dest.mkdir()
        (dest/"anchors.json").touch()
        (dest/"cpu-limits.json").write_bytes(raw+b" "*(i-123))
    monkeypatch.setattr(cpu_pg,"known_batches",lambda:{})
    send=Mock()
    monkeypatch.setattr(cpu_pg,"execute",send)
    assert cpu_pg.import_completed(tmp_path)==24
    assert [len(c.args[0]) for c in send.call_args_list]==[10,10,4]
    send.side_effect=RuntimeError("postgres unavailable")
    with pytest.raises(RuntimeError,match="unavailable"):
        cpu_pg.import_completed(tmp_path)
    assert (folder/"cpu-limits.json").read_bytes()==raw


def test_owner_enrichment_fills_only_missing_fields(tmp_path):
    folder,_=sidecar(tmp_path)
    sql=cpu_pg.transaction([cpu_pg.read_batch(folder)],enrich=True)
    assert "UPDATE telemetry.energy" in sql
    assert "t.cores IS NULL AND t.reason_union IS NULL" in sql
    assert "t IS DISTINCT FROM s" in sql
    with pytest.raises(ValueError):
        cpu_pg.transaction([])


def test_psql_roles_and_admission(monkeypatch):
    import subprocess
    calls=[]
    def run(args,**kw):
        calls.append((args,kw))
        return subprocess.CompletedProcess(args,0,b'{"bytes":1,"batches":{"segment-1":"a"}}')
    monkeypatch.setattr(cpu_pg.subprocess,"run",run)
    assert cpu_pg.known_batches()=={"segment-1":"a"}
    assert "telemetry_reader" in calls[-1][0]
    assert calls[-1][1]["check"]
    monkeypatch.setattr(cpu_pg,"transaction",lambda batches,**kw:"SELECT 1;")
    cpu_pg.execute([{}])
    assert "telemetry_ingest" in calls[-1][0]
    cpu_pg.execute([{}],enrich=True)
    assert "postgres" in calls[-1][0]
    monkeypatch.setattr(cpu_pg,"DB_CAP",1)
    with pytest.raises(RuntimeError,match="cap"):
        cpu_pg.known_batches()


def test_direct_failure_never_falls_back_to_legacy(tmp_path,monkeypatch):
    import r17_row_events
    c=Mock()
    c.__enter__=Mock(return_value=c)
    c.__exit__=Mock(return_value=False)
    monkeypatch.setattr(hw,"check_room",Mock())
    monkeypatch.setattr(hw,"connect",lambda root:c)
    monkeypatch.setattr(hw,"init",Mock())
    monkeypatch.setattr(hw,"import_windows",Mock())
    monkeypatch.setattr(hw,"import_polls",Mock())
    monkeypatch.setattr(r17_row_events,"import_rows",Mock())
    segments=Mock()
    monkeypatch.setattr(hw,"import_completed_segments",segments)
    monkeypatch.setattr(cpu_pg,"import_completed",Mock(side_effect=RuntimeError("offline")))
    with pytest.raises(RuntimeError,match="direct CPU import failed"):
        hw.main(["--import-only","--cpu-postgres"],root=tmp_path)
    segments.assert_called_once_with(c,tmp_path,cpu_postgres=True)
    with pytest.raises(SystemExit):
        hw.main(["--import-only","--cpu-postgres","--mirror-thermal"],root=tmp_path)
