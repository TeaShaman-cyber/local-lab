import hashlib
from unittest.mock import Mock

import hardware_warehouse as hw
import polls_pg as pg
import pytest


def full(seq, now):
    row=dict.fromkeys(hw.FIELDS,0)
    row.update(seq=seq,now=now)
    return b"[date] EcPair full "+",".join(str(row[k]) for k in hw.FIELDS).encode()+b"\n"


def test_append_only_delta_and_unknown_wall_time():
    prefix=full(1,1000)
    raw=prefix+full(2,2000)+b"unfinished"
    run=hw.poll_run_id("source",prefix,hw.parse_polls(prefix))
    prior={run:(hashlib.sha256(prefix).hexdigest(),len(prefix),1,1)}
    batches=pg.poll_batches(raw,"source",prior)
    assert len(batches)==1
    b=batches[0]
    assert b["polls"][0][:3]==(run,2,None)
    assert len(b["polls"])==1
    assert b["poll_receipts"][0][2:]==(len(prefix+full(2,2000)),2,2)


def test_mutated_prefix_fails_before_delivery():
    raw=full(1,1000)+full(2,2000)
    run=hw.poll_run_id("source",raw,hw.parse_polls(raw))
    with pytest.raises(ValueError,match="prefix"):
        pg.poll_batches(raw,"source",{run:("wrong",len(raw),2,2)})


def test_unchanged_run_skipped():
    raw=full(1,1000)
    run=hw.poll_run_id("source",raw,hw.parse_polls(raw))
    assert pg.poll_batches(raw,"source",{run:(hashlib.sha256(raw).hexdigest(),len(raw),1,1)})==[]


def test_smart_late_link_is_append_only():
    data=pg.transaction({"smart_links":[("r",10,2)],"poll_receipts":[("s","r",100,2,2)]})
    assert "UPDATE " not in data
    assert data.count("BEGIN;")==data.count("COMMIT;")==1
    assert "telemetry.smart_links" in data


def test_failure_does_not_fall_back(tmp_path,monkeypatch):
    monkeypatch.setattr(pg,"import_log",Mock(side_effect=RuntimeError("offline")))
    result=hw.import_direct_polls(tmp_path,"source")
    assert isinstance(result,RuntimeError)


def smart_full(seq, now):
    row=dict.fromkeys(hw.FIELDS,0)
    row.update(seq=seq,now=now,mode=2,level=1,ack=1,ec_max=66,cpu_valid=1,package=68,hottest=67,post_level=128)
    return b"[date] EcPair full "+",".join(str(row[k]) for k in hw.FIELDS).encode()+b"\n"


def test_late_link_for_already_committed_record():
    records=(
        b"[date] SmartDecision tick=2001 reason=invalid_input level=1 request=128 set_ok=1\n"
        b"[date] SmartInputs tick=2001 valid=0 cpu_valid=1 epoch=1 package=68 hottest=67 ec_max=66 sensor0=66 selected=0\n"
        b"[date] SmartTiming tick=2001 age_ms=501 future=0 gap_ms=1000 ack_before=1 pending_after=0 observed_after=128\n"
    )
    prefix=smart_full(1,1000)+records
    first,=pg.poll_batches(prefix,"source",{})
    receipt=first["poll_receipts"][0]
    assert len(first["smart_records"])==3 and not first["smart_links"]
    prior={receipt[1]:(receipt[0],*receipt[2:])}
    later,=pg.poll_batches(prefix+smart_full(2,2000),"source",prior)
    assert later["smart_records"]==[]
    assert [r[2] for r in later["smart_links"]]==[2,2,2]
    assert [r[:2] for r in later["smart_links"]]==[r[:2] for r in first["smart_records"]]


def test_run_identity_preserved_on_service_restart():
    marker=b"[date] Port backend: PawnIO 2.2.0\n"
    one=full(1,1000)
    two=marker+full(1,100)
    first,second=pg.poll_batches(one+two,"source",{})
    assert first["polls"][0][0]!=second["polls"][0][0]
    assert second["polls"][0][0]==hw.poll_run_id("source",two,hw.parse_polls(two),True)


def test_r17_spool_digest_and_integrated_row(tmp_path):
    import r17_row_events as r17
    from r17_row import Observation
    record=r17.encode(Observation("failed",None,None,None,None,"read failed"),1,2,1000000,2000000,"test")
    path=tmp_path/(pg.digest(record)+".json")
    path.write_bytes(record)
    raw=b"[date] EcPair r17 v1 1,2,1000000,2000000,2,-,-,-,-,0\n"
    batch=pg.r17_batch(raw,"source",tmp_path)
    assert len(batch["r17_rows"])==2 and len(batch["r17_log_positions"])==1
    assert batch["r17_rows"][1]==r17.record_row(record,path.stem)
    path.write_bytes(record+b" ")
    with pytest.raises(ValueError,match="digest"):
        pg.r17_batch(raw,"source",tmp_path)


def test_import_log_replays_only_uncommitted_suffix(tmp_path,monkeypatch):
    raw=full(1,1000)+full(2,2000)
    source=tmp_path/"log"
    source.write_bytes(raw)
    monkeypatch.setattr(hw,"_read_poll_snapshot",lambda source:raw)
    monkeypatch.setattr(pg,"known_receipts",lambda:{})
    deliver=Mock()
    monkeypatch.setattr(pg,"deliver",deliver)
    pg.import_log(tmp_path,source)
    batch=deliver.call_args.args[0]
    assert len(batch["polls"])==2
    receipt=batch["poll_receipts"][0]
    monkeypatch.setattr(pg,"known_receipts",lambda:{receipt[1]:(receipt[0],*receipt[2:])})
    deliver.reset_mock()
    pg.import_log(tmp_path,source)
    assert deliver.call_count==1 and not any(deliver.call_args.args[0].values())


def test_deliver_and_storage_admission(monkeypatch):
    psql=Mock(return_value=b'{"bytes":1,"runs":{}}')
    monkeypatch.setattr(pg.cpu_pg,"psql",psql)
    assert pg.known_receipts()=={}
    pg.deliver({"smart_links":[("r",10,2)]})
    assert psql.call_args.args==("telemetry_ingest",)
    assert b"COMMIT;" in psql.call_args.kwargs["data"]
    monkeypatch.setattr(pg.cpu_pg,"DB_CAP",1)
    with pytest.raises(RuntimeError,match="cap"):
        pg.known_receipts()
    monkeypatch.setattr(pg,"MAX_PAYLOAD",1)
    with pytest.raises(ValueError,match="byte bound"):
        pg.transaction({"smart_links":[("r",10,2)]})
