"""Portable collector tests, no hardware or Windows dependency."""
import duckdb
import p71_warehouse as p
import pytest


def test_snapshot_is_idempotent_and_preserves_partial_tail(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    log = source / "TPFanControl.log"
    log.write_bytes(b"first\r\npartial")
    with duckdb.connect() as c:
        p.init(c)
        assert p.import_logs(c, source) == 1
        assert p.import_logs(c, source) == 0
        log.write_bytes(b"first\r\npartial done\r\n")
        assert p.import_logs(c, source) == 1
        assert c.execute("select data from fan_file_snapshots order by bytes").fetchall() == [
            (b"first\r\n",), (b"first\r\npartial done\r\n",)]


def test_explicit_sources_only(tmp_path):
    (tmp_path / "TPFanControl_csv.txt").write_bytes(b"12:00:00; 1; 1000/1100; 1; 55;\n")
    (tmp_path / "TPFanControl.ini").write_text("private")
    with duckdb.connect() as c:
        p.init(c)
        assert p.import_logs(c, tmp_path) == 1
        assert c.execute("select filename from fan_file_snapshots").fetchall() == [("TPFanControl_csv.txt",)]


def test_capture_failure_keeps_logs(tmp_path, monkeypatch):
    (tmp_path / "TPFanControl.log").write_bytes(b"data\n")
    root = tmp_path / "db"
    root.mkdir()
    monkeypatch.setattr(p.h, "check_room", lambda _: None)
    def failed(*args, **kwargs):
        raise RuntimeError("no ACPI")
    monkeypatch.setattr(p.h, "capture", failed)
    result = p.collect(root, tmp_path, 30)
    assert result["result"] == "DEGRADED"
    with duckdb.connect(str(root / "hardware.duckdb"), read_only=True) as c:
        assert c.execute("select count(*) from fan_file_snapshots").fetchone() == (1,)


def test_log_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(p, "MAX_FILE", 4)
    (tmp_path / "TPFanControl.log").write_bytes(b"long\n")
    with duckdb.connect() as c:
        p.init(c)
        with pytest.raises(ValueError, match="bound"):
            p.import_logs(c, tmp_path)
        assert c.execute("select count(*) from fan_file_snapshots").fetchone() == (0,)


def test_share_contains_only_allowlisted_data(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "TPFanControl.log").write_bytes(b"private host name\n")
    (source / "TPFanControl_csv.txt").write_bytes(
        b"12:00:00; 55; 1000/1100; 1; 55;\n"
        b"12:00:01; private user; 1/2; 1; 55;\n")
    root = tmp_path / "db"
    root.mkdir()
    with duckdb.connect(str(root / "hardware.duckdb")) as c:
        p.init(c)
        p.import_logs(c,source)
    target = tmp_path / "share.duckdb"
    p.share(root,target)
    with duckdb.connect(str(target),read_only=True) as c:
        assert c.execute("show tables").fetchall() == [
            ("acpi_summary",), ("fan_csv",)]
        assert c.execute("select clock,fan1_rpm_reported,fan2_rpm_reported,level_reported from fan_csv").fetchall() == [
            ("12:00:00",1000,1100,1)]
    with pytest.raises(FileExistsError):
        p.share(root,target)


def test_locale_clock_and_numeric_allowlist():
    raw = (b"7:05:01 AM; 55; 1000/1100; 1; 55;\n"
           b"7:05:02 PM; 55; 1000/1100; 1; 55;\n"
           b"23:05:03; 55; 1000/1100; 1; 55;\n"
           b"27:05:04; 55; 1000/1100; 1; 55;\n"
           b"13:05:05 AM; 55; 1000/1100; 1; 55;\n"
           b"7:75:01 AM; 55; 1000/1100; 1; 55;\n")
    assert [r[1] for r in p.safe_csv(raw)] == ["7:05:01 AM","7:05:02 PM","23:05:03"]
