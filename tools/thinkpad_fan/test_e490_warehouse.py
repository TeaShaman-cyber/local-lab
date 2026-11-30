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
