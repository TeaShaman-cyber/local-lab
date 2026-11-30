import json
from pathlib import Path
from types import SimpleNamespace

import hardware_warehouse as h
import pytest


def fake_capture(tmp_path, monkeypatch, *, session_reply=b"Microsoft-Windows-Kernel-Acpi"):
    calls = []
    def command(args):
        calls.append(args)
        return SimpleNamespace(returncode=1)
    def checked(args):
        calls.append(args)
        if args[1] == "start":
            Path(args[args.index("-o")+1]).write_bytes(b"ETL")
        if args[1] == "query":
            return session_reply
        return b""
    monkeypatch.setattr(h, "command", command)
    monkeypatch.setattr(h, "checked", checked)
    monkeypatch.setattr(h, "anchor", lambda: {"tick_before": 1, "tick_after": 1, "unix_ns": 1000})
    monkeypatch.setattr(h.time, "sleep", lambda seconds: calls.append(["sleep", seconds]))
    return calls


def test_acpi_capture_uses_own_session_and_no_cpu_sampler(tmp_path, monkeypatch):
    calls = fake_capture(tmp_path, monkeypatch)
    folder = h.capture(tmp_path, 30, acpi_only=True)
    assert folder.parent.name == "acpi-etl"
    assert (folder/"providers.txt").read_text().strip() == "Microsoft-Windows-Kernel-Acpi 0x3 4"
    assert (folder/"hardware.etl").read_bytes() == b"ETL"
    assert len(json.loads((folder/"anchors.json").read_text())) == 2
    assert not (folder/"cpu-limits.json").exists()
    assert ["sleep", 30] in calls
    assert ["logman", "stop", h.ACPI_SESSION, "-ets"] in calls
    assert calls[-1] == ["logman", "query", h.ACPI_SESSION, "-ets"]


def test_acpi_capture_provider_mismatch_stops_without_completed_segment(tmp_path, monkeypatch):
    calls = fake_capture(tmp_path, monkeypatch, session_reply=b"wrong provider")
    with pytest.raises(RuntimeError, match="provider readback mismatch"):
        h.capture(tmp_path, 30, acpi_only=True)
    assert ["logman", "stop", h.ACPI_SESSION, "-ets"] in calls
    assert not list(tmp_path.rglob("anchors.json"))


def test_e490_capture_failure_preserves_base_import(tmp_path, monkeypatch):
    import e490_warehouse as e
    calls = []
    monkeypatch.setattr(h, "main", lambda argv, **kw: calls.append((argv,kw)))
    monkeypatch.setattr(h, "check_room", lambda root: None)
    def fail(*args, **kwargs):
        raise RuntimeError("capture rejected")
    monkeypatch.setattr(h, "capture", fail)
    result = e.run(tmp_path, 30)
    assert calls == [(["--import-only"], {"root": tmp_path/"warehouse", "source": tmp_path/"TPFan"/"TPFanControl.log"})]
    assert result["result"] == "DEGRADED"
    assert "capture rejected" in result["capture_error"]


def test_e490_incomplete_segment_retained_without_new_capture(tmp_path, monkeypatch):
    import e490_warehouse as e
    old = tmp_path/"warehouse"/"acpi-etl"/"segment-1"
    old.mkdir(parents=True)
    (old/"hardware.etl").write_bytes(b"retained")
    monkeypatch.setattr(h, "main", lambda *a, **kw: None)
    monkeypatch.setattr(h, "check_room", lambda root: None)
    def forbidden(*a, **kw):
        pytest.fail("cannot accumulate traces past an incomplete segment")
    monkeypatch.setattr(h, "capture", forbidden)
    result=e.run(tmp_path,30)
    assert result["result"] == "DEGRADED"
    assert "incomplete" in result["capture_error"]
    assert (old/"hardware.etl").read_bytes() == b"retained"


def test_acpi_activity_keeps_raw_fields_and_unknown_versions():
    import duckdb

    with duckdb.connect() as c:
        h.init(c)
        rows = [
            (7, 0, {"AmlMethodName": r"\_GPE._L6F", "AmlMethodState": 1, "AmlElapsedTime": 0}),
            (11, 0, {"ThermalZoneDeviceInstance": r"\_TZ.THM0", "Temperature": 3532}),
            (23, 0, {"AmlMethodName": r"\_GPE._L6F", "Frequency": 60}),
            (7, 1, {"AmlMethodName": "UNKNOWN", "AmlMethodState": 7}),
        ]
        for ordinal, (eid, version, properties) in enumerate(rows):
            c.execute("insert into events values (?,?,?,?,?,?,?,?,?,?,?)", [
                "trace", ordinal, 100+ordinal, "c514638f-7723-485b-bcfc-96565d735d4a",
                "Microsoft-Windows-Kernel-Acpi", eid, version, 0, 0, 4,
                json.dumps({"process_id": 4, "thread_id": 344, "properties": properties})])
        result = c.execute("select event_id,version,method_name,method_state,elapsed_raw,frequency_raw,thermal_zone,temperature_raw from acpi_activity order by ordinal").fetchall()
        assert result == [
            (7,0,r"\_GPE._L6F",1,0,None,None,None),
            (11,0,None,None,None,None,r"\_TZ.THM0",3532),
            (23,0,r"\_GPE._L6F",None,None,60,None,None),
            (7,1,None,None,None,None,None,None),
        ]



def test_e490_success_imports_real_db_and_retains_profile(tmp_path, monkeypatch):
    import sys

    import e490_warehouse as e

    warehouse=tmp_path/"warehouse"
    segment=warehouse/"acpi-etl"/"segment-1"
    monkeypatch.setattr(h, "main", lambda *a, **kw: None)
    monkeypatch.setattr(h, "check_room", lambda root: None)
    def capture(root, seconds, *, acpi_only):
        assert (root,seconds,acpi_only) == (warehouse,30,True)
        segment.mkdir(parents=True)
        (segment/"hardware.etl").write_bytes(b"synthetic ETL")
        (segment/"anchors.json").write_text(json.dumps([
            {"tick_before": 100, "tick_after": 102, "unix_ns": 1000000000},
            {"tick_before": 200, "tick_after": 202, "unix_ns": 1100000000},
        ]))
        return segment
    monkeypatch.setattr(h, "capture", capture)
    event=dict(timestamp="1970-01-01T00:00:01.023456789Z",
               provider_id="c514638f-7723-485b-bcfc-96565d735d4a",
               provider_name="Microsoft-Windows-Kernel-Acpi",event_id=7,
               version=0,task=105,opcode=0,level=4,
               properties={"AmlMethodName":r"\_GPE._L6F","AmlMethodState":1})
    reader=SimpleNamespace(EtlReader=lambda path: SimpleNamespace(
        read_all=lambda: [SimpleNamespace(to_dict=lambda: event)]))
    monkeypatch.setitem(sys.modules,"pyetwkit._core",reader)
    assert e.run(tmp_path,30) == {"result":"OK","capture":"segment-1"}
    e.import_segments(warehouse,[segment])
    with h.connect(warehouse) as c:
        assert c.execute("select count(*) from events").fetchone() == (1,)
        assert c.execute("select mode from capture_batches").fetchone() == ("acpi-only/circular16MiB",)
        assert c.execute("select method_name from acpi_activity").fetchone() == (r"\_GPE._L6F",)


@pytest.mark.parametrize("outcome,exit_code", [("OK",0),("DEGRADED",1),("FAILED",None)])
def test_e490_main_publishes_status_and_restores_streams(tmp_path, monkeypatch, outcome, exit_code):
    import sys

    import e490_warehouse as e

    (tmp_path/"warehouse").mkdir()
    monkeypatch.setattr(sys,"argv",["e490_warehouse","--root",str(tmp_path)])
    original=(sys.stdout,sys.stderr)
    # Restore even if a regression replaces the streams with a closed file.
    monkeypatch.setattr(sys,"stdout",original[0])
    monkeypatch.setattr(sys,"stderr",original[1])
    def run(root, seconds):
        assert (root, seconds) == (tmp_path,30)
        if outcome=="FAILED":
            raise RuntimeError("base import failed")
        return {"result":outcome}
    monkeypatch.setattr(e,"run",run)
    if outcome=="FAILED":
        with pytest.raises(RuntimeError,match="base import failed"):
            e.main()
    else:
        assert e.main()==exit_code
    status=json.loads((tmp_path/"warehouse"/"last-run.json").read_text())
    assert status["result"]==outcome
    assert status["ended_ns"]>=status["started_ns"]
    assert not (tmp_path/"warehouse"/"last-run.tmp").exists()
    assert (sys.stdout,sys.stderr)==original


def test_e490_rejects_invalid_duration(tmp_path, monkeypatch):
    import sys

    import e490_warehouse as e

    monkeypatch.setattr(sys,"argv",["e490_warehouse","--root",str(tmp_path),"--seconds","241"])
    with pytest.raises(SystemExit) as exc:
        e.main()
    assert exc.value.code==2


def test_acpi_capture_refuses_existing_session(tmp_path, monkeypatch):
    monkeypatch.setattr(h,"command",lambda args: SimpleNamespace(returncode=0))
    monkeypatch.setattr(h,"checked",lambda args: pytest.fail("unexpected mutation"))
    with pytest.raises(RuntimeError,match="already running"):
        h.capture(tmp_path,30,acpi_only=True)
    assert not list(tmp_path.iterdir())


def test_acpi_capture_failed_stop_readback_keeps_unfinished(tmp_path, monkeypatch):
    calls=fake_capture(tmp_path,monkeypatch)
    replies=iter([1,0])
    monkeypatch.setattr(h,"command",lambda args: SimpleNamespace(returncode=next(replies)))
    with pytest.raises(RuntimeError,match="session still active"):
        h.capture(tmp_path,30,acpi_only=True)
    assert ["logman","stop",h.ACPI_SESSION,"-ets"] in calls
    assert not list(tmp_path.rglob("anchors.json"))


def test_acpi_capture_rejects_empty_file(tmp_path, monkeypatch):
    fake_capture(tmp_path,monkeypatch)
    checked=h.checked
    def empty(args):
        out=checked(args)
        if args[1]=="start":
            Path(args[args.index("-o")+1]).write_bytes(b"")
        return out
    monkeypatch.setattr(h,"checked",empty)
    with pytest.raises(RuntimeError,match="missing or empty"):
        h.capture(tmp_path,30,acpi_only=True)
    assert not list(tmp_path.rglob("anchors.json"))


def test_acpi_capture_rejects_invalid_duration(tmp_path):
    with pytest.raises(ValueError,match="seconds"):
        h.capture(tmp_path,0,acpi_only=True)
