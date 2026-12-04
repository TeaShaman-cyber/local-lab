import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import hardware_warehouse as hw
import pytest
import remaining_pg as p


def test_trace_atomic_metadata_and_loss(tmp_path, monkeypatch):
    folder=tmp_path/"segment-1"
    folder.mkdir()
    (folder/"hardware.etl").write_bytes(b"trace")
    (folder/"anchors.json").write_text(json.dumps([
        {"tick_before":100,"tick_after":102,"unix_ns":1000000000},
        {"tick_before":200,"tick_after":202,"unix_ns":1100000000}]))
    event=dict(timestamp="1970-01-01T00:00:01.123456789Z",provider_id="test",
               provider_name="MSNT_SystemTrace",event_id=1,version=0,task=0,opcode=0,level=0,
               properties={"EventsLost":3,"BuffersLost":2,"raw":b"abc"})
    reader=Mock(return_value=SimpleNamespace(read_all=lambda:[SimpleNamespace(to_dict=lambda:event)]))
    monkeypatch.setitem(sys.modules,"pyetwkit._core",SimpleNamespace(EtlReader=reader))
    batch=p.trace_batch(folder,p.trace_identity(folder))
    assert batch["capture_batches"][0][3:5]==(3,2)
    assert batch["events"][0][2]==1123456789
    assert batch["events"][0][-1]["properties"]["raw"]=={"encoding":"base64","data":"YWJj"}
    assert len(batch["trace_anchors"])==1
    sql=p.transaction(batch)
    assert sql.count("BEGIN;")==sql.count("COMMIT;")==1
    assert "telemetry.imports" in sql


def test_archive_receipts_prevent_reimport(tmp_path,monkeypatch):
    folder=tmp_path/"etl"/"segment-1"
    folder.mkdir(parents=True)
    (folder/"hardware.etl").write_bytes(b"old")
    (folder/"anchors.json").touch()
    identity=p.trace_identity(folder)
    monkeypatch.setattr(p,"known_traces",lambda:{identity})
    reader=Mock()
    monkeypatch.setattr(p,"trace_batch",reader)
    assert p.import_traces(tmp_path)==0
    reader.assert_not_called()


def test_eventlog_capped_receipt_and_watermark(monkeypatch):
    monkeypatch.setattr(hw,"LIMIT",1)
    monkeypatch.setattr(hw,"checked",lambda args,timeout: b"")
    monkeypatch.setattr(hw.time,"time_ns",lambda:10**18)
    batch=p.windows_batch("System",("Netwtw06",),None)
    assert batch["windows_batches"]==[("System",10**18,7*86400000,0,False)]
    assert not batch["windows_events"]
    assert "telemetry.windows_batches" in p.transaction(batch)


def test_full_direct_mode_never_opens_legacy(tmp_path,monkeypatch):
    monkeypatch.setattr(hw,"check_room",Mock())
    monkeypatch.setattr(hw,"connect",Mock(side_effect=AssertionError("legacy write")))
    monkeypatch.setattr(hw,"import_direct_cpu",Mock(return_value=None))
    monkeypatch.setattr(hw,"import_direct_polls",Mock(return_value=None))
    monkeypatch.setattr(p,"import_remaining",Mock(return_value=None))
    hw.main(["--import-only","--postgres"],root=tmp_path)
    hw.connect.assert_not_called()
    p.import_remaining.assert_called_once_with(tmp_path)


def test_acoustic_batch_delivery_and_reject(tmp_path,monkeypatch):
    folder=tmp_path/"acoustic-high-duty"
    folder.mkdir()
    (tmp_path/"acoustic-import.enabled").touch()
    t=1795948430599729500
    data={"schema":2,"first_utc_ns":t,"sample_rate":48000,"sample_count":48000,
          "bands_hz":[25,1000,4000,8000,12000,16000],
          "seconds":[[0,[-40,-50,-60,-70,-80],[[5000,-70,12],[9574,-80,20],[14000,-90,8]]]],
          "gap_ns":0}
    (folder/f"trace-{t}.json").write_text(json.dumps(data))
    (folder/"trace-1.json").write_text("{}")
    monkeypatch.setattr(p.pg,"psql",lambda *a,**kw:b"[]")
    send=Mock()
    monkeypatch.setattr(p,"deliver",send)
    assert p.import_acoustic(tmp_path)==(1,1)
    batch=send.call_args.args[0]
    assert batch["acoustic_captures"][0][1]==t
    assert batch["acoustic_seconds"][0][-1][1]==[9574.,-80.,20.]
    assert "telemetry.acoustic_seconds" in p.transaction(batch)


def test_disabled_acoustic_has_no_database_calls(tmp_path,monkeypatch):
    call=Mock()
    monkeypatch.setattr(p.pg,"psql",call)
    assert p.import_acoustic(tmp_path)==(0,0)
    call.assert_not_called()


def test_size_admission_is_source_specific(monkeypatch):
    monkeypatch.setattr(p.pg,"psql",lambda *a,**kw:json.dumps([p.ETL_CAP,p.ETL_CAP]).encode())
    p.size_admission()
    with pytest.raises(RuntimeError,match="cap"):
        p.size_admission(True)
    monkeypatch.setattr(p.pg,"psql",lambda *a,**kw:json.dumps([p.pg.DB_CAP,0]).encode())
    with pytest.raises(RuntimeError,match="cap"):
        p.size_admission()


def test_remaining_failure_does_not_skip_other_sources(tmp_path,monkeypatch):
    monkeypatch.setattr(p,"import_traces",Mock(side_effect=RuntimeError("cap")))
    windows=Mock()
    acoustic=Mock()
    monkeypatch.setattr(p,"import_windows",windows)
    monkeypatch.setattr(p,"import_acoustic",acoustic)
    with pytest.raises(RuntimeError,match="evidence retained"):
        p.import_remaining(tmp_path)
    windows.assert_called_once_with()
    acoustic.assert_called_once_with(tmp_path)


def test_windows_watermark_excludes_capped(monkeypatch):
    monkeypatch.setattr(hw,"CHANNELS",{"System":()})
    q=Mock(return_value=b'{"System":999}')
    monkeypatch.setattr(p.pg,"psql",q)
    batch=Mock(return_value={"windows_batches":[("System",1000,3600000,0,False)]})
    monkeypatch.setattr(p,"windows_batch",batch)
    send=Mock()
    monkeypatch.setattr(p,"deliver",send)
    p.import_windows()
    assert "WHERE NOT capped" in q.call_args.kwargs["sql"]
    batch.assert_called_once_with("System",(),999)
    send.assert_called_once()


def test_catalog_is_read_only_and_excludes_recent(tmp_path,monkeypatch):
    import duckdb
    path=tmp_path/"hardware.duckdb"
    with duckdb.connect(str(path)) as c:
        hw.init(c)
        for i in range(5):
            sha=str(i)*64
            c.execute("insert into imports values (?,?,?,?)",[sha,"source",100,1])
            c.execute("insert into capture_batches values (?,?,?,?,?,?)",[sha,i,i+1,0,0,"circular16MiB"])
    before=path.read_bytes()
    send=Mock()
    monkeypatch.setattr(p,"deliver",send)
    assert p.archive_existing(tmp_path)==2
    assert [r[0] for r in send.call_args.args[0]["etl_archive"]]==["0"*64,"1"*64]
    assert path.read_bytes()==before


def test_pg_acpi_summary_preserves_existing_qualification(monkeypatch):
    from acpi_summary import summarize_postgres
    sha="a"*64
    payload={"captures":[[sha,1,1000000000,0,0,"circular16MiB"]],
             "events":[[sha,7,0,"c514638f-7723-485b-bcfc-96565d735d4a",
                        {"properties":{"AmlMethodName":r"\_GPE._L6F","AmlMethodState":1}}],
                       [sha,2,0,"c514638f-7723-485b-bcfc-96565d735d4a",
                        {"properties":{"GpeRegister":9,"UnexpectedEventMap":4}}]]}
    monkeypatch.setattr(p.pg,"psql",lambda *a,**kw:json.dumps(payload).encode())
    row=summarize_postgres(3)["captures"][0]
    assert row["provider_records"]==2
    assert row["methods"][0]["starts"]==1
    assert row["unexpected_gpe"]==[{"register":9,"mask":4,"records":1}]


def test_acpi_pg_reader_rejects_bad_limit():
    from acpi_summary import summarize_postgres
    with pytest.raises(ValueError,match="limit"):
        summarize_postgres(65)


def test_full_postgres_profile_excludes_mirror():
    import xml.etree.ElementTree as ET

    from acpi_spool_task import spool_task_xml
    from hardware_task import NS, task_xml
    task=ET.fromstring(task_xml("S-1-5-21-1","2026-12-04T20:00:00",postgres=True))
    assert task.findtext(".//{"+NS+"}Arguments").endswith("--seconds 240 --postgres")
    with pytest.raises(ValueError):
        task_xml("S-1-5-21-1","2026-12-04T20:00:00",postgres=True,mirror_thermal=True)
    task=ET.fromstring(spool_task_xml("S-1-5-21-1","2026-12-04T20:00:00","pythonw.exe","acpi_spool.py","l14",postgres=True))
    assert task.findtext(".//{"+NS+"}Arguments").endswith("l14 --limit 3 --postgres")
    assert task.findtext(".//{"+NS+"}RunLevel")=="LeastPrivilege"
    with pytest.raises(ValueError):
        spool_task_xml("S-1-5-21-1","2026-12-04T20:00:00","pythonw.exe","acpi_spool.py","e490",postgres=True)


def test_trace_delivery_uses_existing_insert_role(monkeypatch):
    check=Mock()
    call=Mock()
    monkeypatch.setattr(p,"size_admission",check)
    monkeypatch.setattr(p.pg,"psql",call)
    p.deliver({"etl_archive":[("a"*64,"source",100,1)]})
    assert call.call_args.args==("telemetry_ingest",)
    assert b"COMMIT;" in call.call_args.kwargs["data"]
    check.assert_called_once_with(False)


def test_new_trace_import_admission(tmp_path,monkeypatch):
    folder=tmp_path/"etl"/"segment-1"
    folder.mkdir(parents=True)
    (folder/"hardware.etl").write_bytes(b"trace")
    (folder/"anchors.json").touch()
    monkeypatch.setattr(p,"known_traces",lambda:set())
    check=Mock()
    monkeypatch.setattr(p,"size_admission",check)
    monkeypatch.setattr(p,"compact_trace",lambda folder,sha:{"imports":[(sha,"source",5,1)]})
    send=Mock()
    monkeypatch.setattr(p,"deliver",send)
    assert p.import_traces(tmp_path)==1
    assert send.call_args.kwargs=={}
    check.assert_called_once_with(False)


def test_compact_trace_retains_source_receipt_not_events(monkeypatch):
    sha="a"*64
    batch={"events":[(sha,0,1,"p","name",7,0,0,0,0,{})],
           "imports":[(sha,"source",100,1)],
           "capture_batches":[(sha,1,2,0,0,"circular16MiB")],"trace_anchors":[]}
    monkeypatch.setattr(p,"trace_batch",lambda *a:batch)
    report={"schema":1,"captures":[{"sha":sha,"provider_records":0}]}
    monkeypatch.setattr(p,"summarize_rows",lambda captures,events,limit:report)
    out=p.compact_trace(None,sha)
    assert "events" not in out
    assert out["imports"]==batch["imports"]
    assert out["acpi_reports"]==[(sha,1,report["captures"][0])]
    assert "telemetry.acpi_reports" in p.transaction(out)


def test_compact_import_ignores_full_event_relation_cap(tmp_path,monkeypatch):
    folder=tmp_path/"etl"/"segment-1"
    folder.mkdir(parents=True)
    (folder/"anchors.json").touch()
    (folder/"hardware.etl").write_bytes(b"trace")
    monkeypatch.setattr(p,"known_traces",lambda:set())
    monkeypatch.setattr(p,"compact_trace",lambda folder,sha:{"imports":[(sha,"source",5,1)]})
    check=Mock()
    monkeypatch.setattr(p,"size_admission",check)
    send=Mock()
    monkeypatch.setattr(p,"deliver",send)
    assert p.import_traces(tmp_path)==1
    check.assert_called_once_with(False)
    assert send.call_args.kwargs=={}


def test_mixed_acpi_reports_keep_capture_order(monkeypatch):
    import acpi_summary as a
    old="a"*64
    new="b"*64
    stored={"sha":new,"started_ns":20,"provider_records":7}
    payload={"captures":[[new,20,30,0,0,"circular16MiB"],[old,10,19,0,0,"circular16MiB"]],
             "events":[],"reports":[stored]}
    monkeypatch.setattr(p.pg,"psql",lambda *a,**kw:json.dumps(payload).encode())
    legacy={"sha":old,"provider_records":3}
    calc=Mock(return_value={"schema":1,"captures":[legacy]})
    monkeypatch.setattr(a,"summarize_rows",calc)
    assert a.summarize_postgres(2)["captures"]==[stored,legacy]
    assert calc.call_args.args[0]==[payload["captures"][1]]
