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


def test_cli_collect_and_share(tmp_path, monkeypatch, capsys):
    source = tmp_path / "source"
    source.mkdir()
    (source / "TPFanControl_csv.txt").write_bytes(b"7:05:01 AM; 55; 1000/1100; 1; 55;\n")
    root = tmp_path / "db"
    monkeypatch.setattr(p.h, "check_room", lambda _: None)
    monkeypatch.setattr("sys.argv", ["p71", "--source", str(source), "--output", str(root), "--seconds", "0"])
    assert p.main() == 0
    assert '"result": "OK"' in capsys.readouterr().out
    target = tmp_path / "share.duckdb"
    monkeypatch.setattr("sys.argv", ["p71", "--output", str(root), "--share", str(target)])
    assert p.main() == 0
    assert target.is_file()


@pytest.mark.parametrize("args", [
    [], ["--output", "db"], ["--source", "absent", "--output", "db"],
    ["--source", ".", "--output", ".", "--seconds", "241"],
    ["--source", ".", "--output", ".", "--seconds", "0"],
])
def test_cli_rejects_invalid_arguments(args, monkeypatch):
    monkeypatch.setattr("sys.argv", ["p71", *args])
    with pytest.raises(SystemExit) as exc:
        p.main()
    assert exc.value.code == 2


def test_collect_empty_is_degraded(tmp_path, monkeypatch):
    root = tmp_path / "db"
    root.mkdir()
    (tmp_path / "TPFanControl.log").write_bytes(b"partial")
    monkeypatch.setattr(p.h, "check_room", lambda _: None)
    result = p.collect(root, tmp_path, 0)
    assert result["result"] == "DEGRADED"
    assert result["snapshots"] == 0
    assert "log_error" in result


def test_successful_acpi_path_is_passive(tmp_path, monkeypatch):
    root = tmp_path / "db"
    root.mkdir()
    (tmp_path / "TPFanControl.log").write_bytes(b"data\n")
    calls = []
    folder = root / "segment-test"
    def capture(r, seconds, *, acpi_only):
        calls.append((r, seconds, acpi_only))
        return folder
    def import_trace(c, observed, *, mode):
        assert observed == folder
        assert mode == "acpi-only/circular16MiB"
        assert c.execute("select count(*) from fan_file_snapshots").fetchone() == (1,)
    monkeypatch.setattr(p.h, "check_room", lambda _: None)
    monkeypatch.setattr(p.h, "capture", capture)
    monkeypatch.setattr(p.h, "import_trace", import_trace)
    assert p.collect(root,tmp_path,60)["capture"] == folder.name
    assert calls == [(root,60,True)]


def test_csv_rejects_bad_shape_range_and_text():
    raw = (b"\n12:00:00; 55;\n12:00:00; 55; x/2; 1; 55;\n"
           b"12:00:00; 55; 65536/2; 1; 55;\n"
           b"12:00:00; 55; 1/2; 256; 55;\n"
           b"12:00:00; 55; 1/2; 1; -129;\n")
    assert list(p.safe_csv(raw)) == []


def test_historical_snapshots_do_not_mask_missing_current_source(tmp_path, monkeypatch):
    root = tmp_path / "db"
    root.mkdir()
    log = tmp_path / "TPFanControl.log"
    log.write_bytes(b"data\n")
    monkeypatch.setattr(p.h, "check_room", lambda _: None)
    assert p.collect(root,tmp_path,0)["result"] == "OK"
    duplicate = p.collect(root,tmp_path,0)
    assert duplicate["result"] == "OK"
    assert duplicate["new_snapshots"] == 0
    log.unlink()
    stale = p.collect(root,tmp_path,0)
    assert stale["result"] == "DEGRADED"
    assert stale["snapshots"] == 1
    assert stale["current_files_observed"] == 0
