"""Budget guards belong at write boundaries, not at every historical read."""
import hashlib
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import cpu_limits
import hardware_warehouse as hw
import pytest


def test_trace_replay_does_not_repeat_disk_scan(tmp_path, monkeypatch):
    (tmp_path / "hardware.etl").write_bytes(b"known trace")
    reader = Mock()
    monkeypatch.setitem(sys.modules, "pyetwkit._core", SimpleNamespace(EtlReader=reader))
    c = Mock()
    c.execute.return_value.fetchone.return_value = (1,)
    guard = Mock()
    hw.import_trace(c, tmp_path, before_write=guard)
    assert c.execute.call_args.args[1] == [hashlib.sha256(b"known trace").hexdigest()]
    guard.assert_not_called()
    reader.assert_not_called()


def test_new_trace_cannot_begin_transaction_without_budget(tmp_path, monkeypatch):
    (tmp_path / "hardware.etl").write_bytes(b"new trace")
    (tmp_path / "anchors.json").write_text(json.dumps([
        {"tick_before": 100, "tick_after": 102, "unix_ns": 1000000000},
        {"tick_before": 200, "tick_after": 202, "unix_ns": 1100000000},
    ]))
    monkeypatch.setitem(sys.modules, "pyetwkit._core", SimpleNamespace(
        EtlReader=lambda path: SimpleNamespace(read_all=lambda: [object()])))
    monkeypatch.setattr(hw, "_etl_rows", lambda sha, events: ([], None, None))
    c = Mock()
    c.execute.return_value.fetchone.return_value = (0,)
    guard = Mock(side_effect=RuntimeError("storage budget"))
    with pytest.raises(RuntimeError, match="storage budget"):
        hw.import_trace(c, tmp_path, before_write=guard)
    guard.assert_called_once_with()
    assert all(call.args[0] != "begin" for call in c.execute.call_args_list)


def test_cpu_replay_preserves_conflict_detection_without_scan(tmp_path, monkeypatch):
    raw = b'{"schema":1,"samples":[],"status":"unavailable"}'
    path = tmp_path / "cpu-limits.json"
    path.write_bytes(raw)
    monkeypatch.setattr(cpu_limits, "init_cpu_limits", Mock())
    c = Mock()
    c.execute.return_value.fetchone.return_value = (hashlib.sha256(raw).hexdigest(),)
    guard = Mock()
    cpu_limits.import_cpu_limits(c, tmp_path, before_write=guard)
    guard.assert_not_called()
    path.write_bytes(raw + b" ")
    assert not cpu_limits.try_import_cpu_limits(c, tmp_path, before_write=guard)
    guard.assert_not_called()


def test_new_cpu_batch_cannot_write_without_budget(tmp_path, monkeypatch):
    (tmp_path / "cpu-limits.json").write_text('{"schema":1,"samples":[],"status":"unavailable"}')
    monkeypatch.setattr(cpu_limits, "init_cpu_limits", Mock())
    c = Mock()
    c.execute.return_value.fetchone.return_value = None
    guard = Mock(side_effect=RuntimeError("storage budget"))
    with pytest.raises(RuntimeError, match="storage budget"):
        cpu_limits.try_import_cpu_limits(c, tmp_path, before_write=guard)
    guard.assert_called_once_with()
    assert all(call.args[0] != "begin" for call in c.execute.call_args_list)


def test_completed_segments_delegate_budget_to_write_boundary(tmp_path, monkeypatch):
    base = tmp_path / "etl"
    base.mkdir()
    for name in ("segment-a", "segment-b", "segment-incomplete"):
        folder = base / name
        folder.mkdir()
        if name != "segment-incomplete":
            (folder / "anchors.json").touch()
    checks = Mock()
    trace = Mock()
    cpu = Mock()
    monkeypatch.setattr(hw, "check_room", checks)
    monkeypatch.setattr(hw, "import_trace", trace)
    monkeypatch.setattr(cpu_limits, "try_import_cpu_limits", cpu)
    hw.import_completed_segments(Mock(), tmp_path)
    assert [c.args[1].name for c in trace.call_args_list] == ["segment-a", "segment-b"]
    assert [c.args[1].name for c in cpu.call_args_list] == ["segment-a", "segment-b"]
    checks.assert_not_called()
    trace.call_args.kwargs["before_write"]()
    cpu.call_args.kwargs["before_write"]()
    assert checks.call_count == 2


def test_budget_probe_failure_aborts_segment_import(tmp_path, monkeypatch):
    folder = tmp_path / "etl" / "segment-1"
    folder.mkdir(parents=True)
    (folder / "anchors.json").touch()
    monkeypatch.setattr(hw, "check_room", Mock(side_effect=OSError("unreadable disk")))
    monkeypatch.setattr(hw, "import_trace", Mock())
    def cpu(c, folder, *, before_write):
        before_write()
    monkeypatch.setattr(cpu_limits, "try_import_cpu_limits", cpu)
    with pytest.raises(RuntimeError, match="storage budget check unavailable"):
        hw.import_completed_segments(Mock(), tmp_path)
