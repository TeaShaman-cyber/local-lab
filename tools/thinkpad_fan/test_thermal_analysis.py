import pytest
import thermal_analysis as a


def test_overlap_keeps_one_row_with_provenance():
    old=[("r",1,100)]
    new=[("r",1,100),("r",2,200)]
    assert a.merge_rows("polls",old,new)==[("r",1,100,"both"),("r",2,200,"postgres")]


def test_conflicting_overlap_is_not_silently_preferred():
    with pytest.raises(ValueError,match="conflicting"):
        a.merge_rows("polls",[("r",1,100)],[("r",1,101)])


def test_duplicate_key_within_source_rejected():
    with pytest.raises(ValueError,match="duplicate"):
        a.merge_rows("polls",[],[("r",1,100),("r",1,100)])


def test_bounded_snapshot_uses_one_read(monkeypatch):
    import json
    from unittest.mock import Mock
    result={name:[] for name in a.SPECS}
    call=Mock(return_value=json.dumps(result).encode())
    monkeypatch.setattr(a.pg,"psql",call)
    assert a.read_postgres(1000000000,2000000000)==result
    call.assert_called_once()
    sql=call.call_args.kwargs["sql"]
    assert "telemetry.energy" in sql and "telemetry.polls" in sql
    assert "telemetry_reader" in call.call_args.args
    with pytest.raises(ValueError):
        a.read_postgres(2,1)


def test_row_overflow_rejected(monkeypatch):
    import json
    result={name:[] for name in a.SPECS}
    result["polls"]=[[1],[2]]
    monkeypatch.setattr(a,"MAX_ROWS",1)
    monkeypatch.setattr(a.pg,"psql",lambda *args,**kwargs:json.dumps(result).encode())
    with pytest.raises(ValueError,match="row bound"):
        a.read_postgres(1000000000,2000000000)


def test_analysis_materializes_typed_rows_and_quality(tmp_path,monkeypatch):
    from unittest.mock import Mock
    poll=dict.fromkeys(a.SPECS["polls"][0],0)
    poll.update(run_id="r",seq=1,wall_ns=1000000000,ok=1,ordered=1,epoch=1,poll_epoch=1,begin_ms=1,end_ms=2,now=3,lo_a=1,hi_a=1,lo_b=1,hi_b=1,rpm_a=2500,rpm_b=2501)
    energy=dict.fromkeys(a.SPECS["energy"][0])
    energy.update(batch_sha="a",sample_index=1,start_ns=1000000000,end_ns=1000000001,package=[1,2,3,4],cores=[[0,2**64-1]],reason_union=2**64-1)
    rows={name:[] for name in a.SPECS}
    rows["polls"]=[tuple(poll.values())]
    rows["energy"]=[tuple(energy.values())]
    monkeypatch.setattr(a,"read_legacy",Mock(return_value=rows))
    monkeypatch.setattr(a,"read_postgres",Mock(return_value=rows))
    with a.open_analysis(tmp_path,0,2000000000) as c:
        assert c.execute("select origin,tach_quality,tach_rpm from poll_tach_quality").fetchone()==("both","dual",2501)
        assert c.execute("select reason_union,json_extract(package,'$[2]') from energy").fetchone()==(2**64-1,"3")
        assert c.execute("select count(*) from esif").fetchone()==(0,)
    assert list(tmp_path.iterdir())==[]


def test_window_uses_half_open_millisecond_boundary():
    sql=a.query_source("esif",1000000001,1001000001)
    assert "start_ms>=1001 AND start_ms<1002" in sql
    assert "coalesce(m.end_ns,e.end_ns)" in a.query_source("mmio",0,10,legacy=True)
