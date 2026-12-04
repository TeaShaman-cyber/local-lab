import json
from unittest.mock import Mock

import pytest
from esif_pg import deliver_pending, run_capture
from test_esif_store import frame


def test_direct_capture_no_sqlite(tmp_path, monkeypatch):
    import esif_store
    import thermal_pg
    collect = Mock(return_value=[frame()])
    send = Mock()
    monkeypatch.setattr(esif_store, "collect_frames", collect)
    monkeypatch.setattr(esif_store, "connect", Mock(side_effect=AssertionError("SQLite forbidden")))
    monkeypatch.setattr(thermal_pg, "send", send)
    capture = run_capture(tmp_path, 1, 1)
    assert send.call_count == 1
    table, rows = send.call_args.args
    assert table == "esif"
    assert rows == [(capture, 0, 1000, 1030, None, "ok", "ok", 62,43,48,45,0,66,62,62,3352)]
    assert not list(tmp_path.glob("*.sqlite*"))
    assert not list(tmp_path.glob("*.pending.json"))
    assert json.loads((tmp_path/(capture+".json")).read_text())["frames"] == [frame()]


def test_failed_send_retains_exact_batch_and_replays(tmp_path, monkeypatch):
    import esif_store
    import thermal_pg
    monkeypatch.setattr(esif_store, "collect_frames", lambda *a, **k: [frame()])
    send = Mock(side_effect=RuntimeError("postgres unavailable"))
    monkeypatch.setattr(thermal_pg, "send", send)
    with pytest.raises(RuntimeError, match="unavailable"):
        run_capture(tmp_path, 1, 1)
    pending, = tmp_path.glob("*.pending.json")
    first = send.call_args.args
    raw = pending.read_bytes()
    send.side_effect = None
    deliver_pending(tmp_path, float("inf"))
    assert send.call_args.args == first
    assert not pending.exists()
    assert pending.with_name(pending.name.replace(".pending","")).read_bytes() == raw


def test_invalid_batch_cannot_send(tmp_path, monkeypatch):
    import esif_store
    import thermal_pg
    monkeypatch.setattr(esif_store, "collect_frames", lambda *a, **k: [dict(frame(),end_ms=0)])
    send=Mock()
    monkeypatch.setattr(thermal_pg,"send",send)
    with pytest.raises(ValueError):
        run_capture(tmp_path, 1, 1)
    send.assert_not_called()


def test_unavailable_batch_persisted_and_failure_reported(tmp_path, monkeypatch):
    import esif_store
    import thermal_pg
    missing=dict(frame(),esif=None,thm0_dk=None,esif_status="unavailable",thm0_status="unavailable")
    monkeypatch.setattr(esif_store,"collect_frames",lambda *a, **k:[missing])
    send=Mock()
    monkeypatch.setattr(thermal_pg,"send",send)
    with pytest.raises(SystemExit) as exc:
        run_capture(tmp_path,1,1)
    assert exc.value.code == 2
    assert send.call_args.args[1][0][7:] == (None,)*9
    assert len(list(tmp_path.glob("*.json"))) == 1


def test_raw_archive_capacity_blocks_collection(tmp_path, monkeypatch):
    import esif_pg
    import esif_store
    (tmp_path/"old.json").write_bytes(b"x")
    monkeypatch.setattr(esif_pg,"CAP",esif_pg.BATCH_CAP)
    collect=Mock()
    monkeypatch.setattr(esif_store,"collect_frames",collect)
    with pytest.raises(RuntimeError,match="cap"):
        run_capture(tmp_path,1,1)
    collect.assert_not_called()


def test_pending_filename_must_match_batch_identity(tmp_path, monkeypatch):
    import thermal_pg
    (tmp_path/("a"*32+".pending.json")).write_text(json.dumps({"capture":"b"*32,"frames":[frame()]}))
    send=Mock()
    monkeypatch.setattr(thermal_pg,"send",send)
    with pytest.raises(ValueError,match="identity"):
        deliver_pending(tmp_path, float("inf"))
    send.assert_not_called()


def test_oversized_pending_is_not_sent(tmp_path, monkeypatch):
    import esif_pg
    import thermal_pg
    (tmp_path/("a"*32+".pending.json")).write_bytes(b"x"*(esif_pg.BATCH_CAP+1))
    send=Mock()
    monkeypatch.setattr(thermal_pg,"send",send)
    with pytest.raises(ValueError,match="bound"):
        deliver_pending(tmp_path,float("inf"))
    send.assert_not_called()
