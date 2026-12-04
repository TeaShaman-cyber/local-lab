"""Real database integration, synthetic native reader boundary; no device access."""
import json
import sys
from types import SimpleNamespace

import duckdb
import hardware_warehouse as h
import pytest


def trace_fixture(tmp_path, monkeypatch, *, drift=0, events=None):
    path = tmp_path / "hardware.etl"
    path.write_bytes(b"synthetic ETL identity")
    (tmp_path / "anchors.json").write_text(json.dumps([
        {"tick_before": 100, "tick_after": 102, "unix_ns": 1000000000},
        {"tick_before": 200, "tick_after": 202, "unix_ns": 1100000000 + drift},
    ]))
    if events is None:
        event = dict(timestamp="1970-01-01T00:00:01.123456789Z",
                     provider_id="test", provider_name="MSNT_SystemTrace",
                     event_id=1, version=0, task=0, opcode=0, level=0,
                     properties={"EventsLost": 3, "BuffersLost": 2, "raw": b"\x00\xff"})
        events = [event]
    calls = []
    def reader(name):
        calls.append(name)
        return SimpleNamespace(read_all=lambda: [
            SimpleNamespace(to_dict=lambda v=v: v) for v in events])
    monkeypatch.setitem(sys.modules, "pyetwkit._core", SimpleNamespace(EtlReader=reader))
    return calls


@pytest.mark.parametrize("drift,expected", [(0, 1), (32000000, 1), (32000001, 0)])
def test_trace_retains_loss_and_only_qualified_anchor(tmp_path, monkeypatch, drift, expected):
    calls = trace_fixture(tmp_path, monkeypatch, drift=drift)
    with duckdb.connect() as c:
        h.init(c)
        checks = []
        h.import_trace(c, tmp_path, before_write=lambda: checks.append(True))
        h.import_trace(c, tmp_path, before_write=lambda: checks.append(True))
        assert checks == [True]
        assert len(calls) == 1
        assert c.execute("select events_lost,buffers_lost from capture_batches").fetchall() == [(3, 2)]
        ns, raw = c.execute("select timestamp_ns,event from events").fetchone()
        assert ns == 1123456789
        assert json.loads(raw)["properties"]["raw"] == {"encoding": "base64", "data": "AP8="}
        assert c.execute("select count(*) from trace_anchors").fetchone() == (expected,)
        assert c.execute("select count(*) from imports").fetchone() == (1,)


def test_empty_trace_is_retained_without_import(tmp_path, monkeypatch):
    trace_fixture(tmp_path, monkeypatch, events=[])
    with duckdb.connect() as c:
        h.init(c)
        with pytest.raises(RuntimeError, match="trace empty"):
            h.import_trace(c, tmp_path)
        assert c.execute("select count(*) from imports").fetchone() == (0,)
        assert (tmp_path / "hardware.etl").exists()


def test_trace_rolls_back_all_rows_on_late_failure(tmp_path, monkeypatch):
    trace_fixture(tmp_path, monkeypatch)
    with duckdb.connect() as c:
        h.init(c)
        c.execute("drop table trace_anchors")
        with pytest.raises(duckdb.Error):
            h.import_trace(c, tmp_path)
        for table in ("imports", "events", "capture_batches"):
            assert c.execute("select count(*) from " + table).fetchone() == (0,)


def test_oversized_trace_never_reaches_reader(tmp_path, monkeypatch):
    calls = trace_fixture(tmp_path, monkeypatch)
    with (tmp_path / "hardware.etl").open("wb") as f:
        f.truncate(32 * 1024**2 + 1)
    with duckdb.connect() as c:
        h.init(c)
        with pytest.raises(ValueError, match="input bound"):
            h.import_trace(c, tmp_path)
        assert calls == []


def event_xml(channel):
    return (f'<Events><Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">'
            f'<System><Provider Name="Netwtw06"/><EventID>6000</EventID>'
            f'<TimeCreated SystemTime="1970-01-01T00:00:01.123456789Z"/>'
            f'<EventRecordID>1</EventRecordID><Channel>{channel}</Channel></System>'
            f'</Event></Events>').encode("utf-16")


def test_eventlog_cap_does_not_advance_watermark_and_retry_deduplicates(monkeypatch):
    monkeypatch.setattr(h, "CHANNELS", {"System": ("Netwtw06",)})
    monkeypatch.setattr(h, "LIMIT", 1)
    now = 10**18
    monkeypatch.setattr(h.time, "time_ns", lambda: now)
    queries = []
    def checked(args, timeout):
        queries.append(args)
        assert timeout == 45
        return event_xml("System")
    monkeypatch.setattr(h, "checked", checked)
    with duckdb.connect() as c:
        h.init(c)
        h.import_windows(c)
        now += 10**9
        monkeypatch.setattr(h, "LIMIT", 2)
        h.import_windows(c)
        now += 10**9
        h.import_windows(c)
        assert c.execute("select lookback_ms,n,capped from windows_batches order by query_ns").fetchall() == [
            (604800000, 1, True), (604800000, 1, False), (3601000, 1, False)]
        assert c.execute("select count(*) from windows_events").fetchone() == (1,)
        assert 'Provider[@Name="Netwtw06"]' in queries[0][3]


def test_eventlog_transaction_rolls_back_if_batch_cannot_commit(monkeypatch):
    monkeypatch.setattr(h, "CHANNELS", {"System": ()})
    monkeypatch.setattr(h, "checked", lambda *args: event_xml("System"))
    with duckdb.connect() as c:
        h.init(c)
        c.execute("drop table windows_batches")
        # Fail the batch INSERT, not the earlier SELECT, with a constraint.
        c.execute("create table windows_batches(channel varchar, query_ns bigint, "
                  "lookback_ms bigint,n bigint check(n=0),capped boolean)")
        with pytest.raises(duckdb.ConstraintException):
            h.import_windows(c)
        assert c.execute("select count(*) from windows_events").fetchone() == (0,)


@pytest.mark.parametrize("data", [b"", event_xml("Other"), b"x"*(32*1024**2+1)])
def test_eventlog_empty_or_invalid_payload(monkeypatch, data):
    monkeypatch.setattr(h, "CHANNELS", {"System": ()})
    monkeypatch.setattr(h, "checked", lambda *args: data)
    with duckdb.connect() as c:
        h.init(c)
        if data:
            with pytest.raises((ValueError, RuntimeError)):
                h.import_windows(c)
            assert c.execute("select count(*) from windows_batches").fetchone() == (0,)
        else:
            h.import_windows(c)
            assert c.execute("select n,capped from windows_batches").fetchall() == [(0, False)]
        assert c.execute("select count(*) from windows_events").fetchone() == (0,)


@pytest.mark.parametrize("status", [[], {}, True, None, 1])
def test_r17_malformed_status_is_a_validation_error(status):
    from r17_row import Observation
    from r17_row_events import decode, encode
    record = json.loads(encode(Observation("failed"), 1, 2, 1000000, 2000000, "fixture"))
    record["status"] = status
    with pytest.raises(ValueError, match="invalid status"):
        decode(json.dumps(record).encode())


@pytest.fixture
def warehouse_main(tmp_path, monkeypatch):
    monkeypatch.setattr(h, "ROOT", tmp_path)
    source = tmp_path / "TPFanControl.log"
    values = dict.fromkeys(h.FIELDS, 0)
    values.update(seq=1, now=1000)
    source.write_bytes(
        b"[28.11.2026 15:09:47] EcPair full "
        + ",".join(str(values[k]) for k in h.FIELDS).encode() + b"\n"
    )
    monkeypatch.setattr(h, "SOURCE", source)
    monkeypatch.setattr(h.shutil, "disk_usage", lambda _: SimpleNamespace(free=20*h.GIB))
    monkeypatch.setattr(h, "CHANNELS", {"System": ()})
    monkeypatch.setattr(h, "checked", lambda *args: event_xml("System"))
    monkeypatch.setattr(sys, "argv", ["warehouse", "--import-only"])
    monkeypatch.setattr(h, "capture", lambda *args: pytest.fail("unexpected capture"))
    segment = tmp_path / "etl" / "segment-1"
    segment.mkdir(parents=True)
    calls = trace_fixture(segment, monkeypatch)
    (segment / "cpu-limits.json").write_text("invalid JSON")
    unfinished = tmp_path / "etl" / "segment-2"
    unfinished.mkdir()
    (unfinished / "hardware.etl").write_bytes(b"unfinished")
    return calls


@pytest.mark.parametrize("optional", ["disabled", "enabled", "failed"])
def test_main_import_replay_preserves_base_telemetry(
    tmp_path, monkeypatch, warehouse_main, capsys, optional
):
    import acoustic_ingest

    if optional != "disabled":
        (tmp_path / "acoustic-import.enabled").touch()
    if optional == "failed":
        def reject(*args):
            raise RuntimeError("optional source unavailable")
        monkeypatch.setattr(acoustic_ingest, "import_optional", reject)

    h.main()
    h.main()
    output = capsys.readouterr().out
    assert ("ACOUSTIC_DEGRADED" in output) == (optional == "failed")
    assert "CPU_LIMIT_IMPORT_REJECTED" in output
    assert "WAREHOUSE (1, 1, 1)" in output
    assert len(warehouse_main) == 1
    with duckdb.connect(str(tmp_path / "hardware.duckdb"), read_only=True) as c:
        assert c.execute("select seq,now from polls").fetchall() == [(1, 1000)]
        assert c.execute("select events_lost,buffers_lost from capture_batches").fetchall() == [(3, 2)]
        assert c.execute("select record_id,event_id from windows_events").fetchall() == [(1, 6000)]
        assert c.execute("select count(*) from windows_batches").fetchone() == (2,)
        assert c.execute("select count(*) from cpu_limit_batches").fetchone() == (0,)
    assert (tmp_path / "etl" / "segment-2" / "hardware.etl").read_bytes() == b"unfinished"


def test_main_capture_mode_passes_duration_and_imports(tmp_path, monkeypatch, warehouse_main):
    monkeypatch.setattr(sys, "argv", ["warehouse", "--seconds", "1"])
    calls = []

    def capture(root, seconds):
        calls.append((root, seconds))
        return root / "etl" / "segment-1"

    monkeypatch.setattr(h, "capture", capture)
    h.main()
    assert calls == [(tmp_path, 1)]
    assert len(warehouse_main) == 1
    with duckdb.connect(str(tmp_path / "hardware.duckdb"), read_only=True) as c:
        assert c.execute("select count(*) from events").fetchone() == (1,)


def test_main_required_poll_failure_preserves_committed_sources(tmp_path, warehouse_main):
    h.SOURCE.write_bytes(b"[date] EcPair full broken\n")
    with pytest.raises(ValueError, match="malformed full poll"):
        h.main()
    with duckdb.connect(str(tmp_path / "hardware.duckdb"), read_only=True) as c:
        assert c.execute("select count(*) from events").fetchone() == (1,)
        assert c.execute("select count(*) from windows_events").fetchone() == (1,)
        assert c.execute("select count(*) from polls").fetchone() == (0,)


@pytest.mark.parametrize("reason", ["budget", "reserve"])
def test_main_storage_refusal_keeps_inputs(tmp_path, monkeypatch, warehouse_main, reason):
    if reason == "budget":
        monkeypatch.setattr(h, "BUDGET", h.HEADROOM)
    else:
        monkeypatch.setattr(h.shutil, "disk_usage", lambda _: SimpleNamespace(free=h.RESERVE))
    before = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(RuntimeError, match="collection paused, no deletion"):
        h.main()
    assert {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before
    assert not warehouse_main
    assert not (tmp_path / "hardware.duckdb").exists()


@pytest.mark.parametrize("seconds", ["0", "241"])
def test_main_invalid_duration_never_opens_warehouse(tmp_path, monkeypatch, warehouse_main, seconds):
    monkeypatch.setattr(sys, "argv", ["warehouse", "--seconds", seconds])
    with pytest.raises(SystemExit) as exc:
        h.main()
    assert exc.value.code == 2
    assert not warehouse_main
    assert not (tmp_path / "hardware.duckdb").exists()


def test_main_mid_import_reserve_refusal_preserves_committed_trace(
    tmp_path, monkeypatch, warehouse_main
):
    # Room at entry and before both segment visits; then refuse EventLog.
    free = iter([20*h.GIB, 20*h.GIB, 20*h.GIB, h.RESERVE])
    monkeypatch.setattr(h.shutil, "disk_usage", lambda _: SimpleNamespace(free=next(free)))
    with pytest.raises(RuntimeError, match="collection paused, no deletion"):
        h.main()
    assert len(warehouse_main) == 1
    with duckdb.connect(str(tmp_path / "hardware.duckdb"), read_only=True) as c:
        assert c.execute("select count(*) from events").fetchone() == (1,)
        assert c.execute("select count(*) from windows_events").fetchone() == (0,)
        assert c.execute("select count(*) from polls").fetchone() == (0,)
    assert h.SOURCE.is_file()

def _capture_fakes(tmp_path, monkeypatch, *, session=b"providers"):
    monkeypatch.setattr(h.time, "time_ns", lambda: 123456789)
    anchors = iter([
        {"tick_before": 100, "tick_after": 101, "unix_ns": 1000000000},
        {"tick_before": 200, "tick_after": 201, "unix_ns": 1100000000},
    ])
    monkeypatch.setattr(h, "anchor", lambda: next(anchors))
    profile = h.Path(h.__file__).with_name("hardware_providers.txt").read_bytes()
    calls = []

    def command(args, timeout=30):
        calls.append(("command", tuple(map(str, args)), timeout))
        return SimpleNamespace(returncode=1, stdout=b"")

    def checked(args, timeout=30):
        calls.append(("checked", tuple(map(str, args)), timeout))
        if args[:2] == ["logman", "query"]:
            return profile if session == b"providers" else session
        return b""

    monkeypatch.setattr(h, "command", command)
    monkeypatch.setattr(h, "checked", checked)
    return profile, calls


def test_capture_writes_bounded_segment_and_stops_owned_session(tmp_path, monkeypatch):
    profile, calls = _capture_fakes(tmp_path, monkeypatch)
    cpu_calls = []
    platform_reader = object()

    def collect_interval(seconds, reader):
        cpu_calls.append((seconds, reader))
        return {"samples": [{"package_w": 10.5}]}

    monkeypatch.setitem(sys.modules, "cpu_limits",
                        SimpleNamespace(collect_interval=collect_interval))
    monkeypatch.setitem(sys.modules, "cpu_limits_windows",
                        SimpleNamespace(PlatformReader=platform_reader))

    folder = h.capture(tmp_path, 7)

    assert folder == tmp_path / "etl" / "segment-123456789"
    assert (folder / "providers.txt").read_bytes() == profile
    assert (folder / "session.txt").read_bytes() == profile
    assert json.loads((folder / "cpu-limits.json").read_text()) == {
        "samples": [{"package_w": 10.5}]
    }
    assert json.loads((folder / "anchors.json").read_text()) == [
        {"tick_before": 100, "tick_after": 101, "unix_ns": 1000000000},
        {"tick_before": 200, "tick_after": 201, "unix_ns": 1100000000},
    ]
    assert cpu_calls == [(7, platform_reader)]
    checked_calls = [args for kind, args, _ in calls if kind == "checked"]
    assert [args[1] for args in checked_calls] == ["start", "query", "stop"]
    assert "-max" in checked_calls[0] and "16" in checked_calls[0]


def test_capture_refuses_existing_owned_session_before_creating_segment(tmp_path, monkeypatch):
    monkeypatch.setattr(
        h, "command",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=b"already running"),
    )
    monkeypatch.setattr(h, "checked", lambda *args, **kwargs: pytest.fail("unexpected checked"))

    with pytest.raises(RuntimeError, match="owned session already running"):
        h.capture(tmp_path, 7)

    assert not (tmp_path / "etl").exists()


def test_capture_provider_readback_mismatch_still_stops_session(tmp_path, monkeypatch):
    _, calls = _capture_fakes(tmp_path, monkeypatch, session=b"missing providers")
    monkeypatch.setitem(
        sys.modules, "cpu_limits",
        SimpleNamespace(collect_interval=lambda *args: pytest.fail("unexpected collection")),
    )
    monkeypatch.setitem(
        sys.modules, "cpu_limits_windows",
        SimpleNamespace(PlatformReader=object()),
    )

    with pytest.raises(RuntimeError, match="provider readback mismatch"):
        h.capture(tmp_path, 7)

    checked_calls = [args for kind, args, _ in calls if kind == "checked"]
    assert [args[1] for args in checked_calls] == ["start", "query", "stop"]
    folder = tmp_path / "etl" / "segment-123456789"
    assert (folder / "providers.txt").is_file()
    assert (folder / "session.txt").read_bytes() == b"missing providers"
    assert not (folder / "cpu-limits.json").exists()
    assert not (folder / "anchors.json").exists()


def test_capture_cpu_failure_still_stops_session_and_retains_segment(tmp_path, monkeypatch):
    profile, calls = _capture_fakes(tmp_path, monkeypatch)

    def reject(*args):
        raise RuntimeError("cpu sampling failed")

    monkeypatch.setitem(sys.modules, "cpu_limits", SimpleNamespace(collect_interval=reject))
    monkeypatch.setitem(
        sys.modules, "cpu_limits_windows",
        SimpleNamespace(PlatformReader=object()),
    )

    with pytest.raises(RuntimeError, match="cpu sampling failed"):
        h.capture(tmp_path, 7)

    checked_calls = [args for kind, args, _ in calls if kind == "checked"]
    assert [args[1] for args in checked_calls] == ["start", "query", "stop"]
    folder = tmp_path / "etl" / "segment-123456789"
    assert (folder / "providers.txt").read_bytes() == profile
    assert (folder / "session.txt").read_bytes() == profile
    assert not (folder / "cpu-limits.json").exists()
    assert not (folder / "anchors.json").exists()


def test_import_polls_rejects_oversized_snapshot_before_parsing(monkeypatch):
    class Huge:
        def __len__(self):
            return 128 * 1024**2 + 1

    reads = []

    class Reader:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, limit):
            reads.append(limit)
            return Huge()

    monkeypatch.setitem(sys.modules, "snapshot", SimpleNamespace(shared_open=lambda _: Reader()))

    with duckdb.connect() as c:
        h.init(c)
        with pytest.raises(RuntimeError, match="exceeds 128MiB"):
            h.import_polls(c, "oversized.log")
        assert c.execute("select count(*) from polls").fetchone() == (0,)

    assert reads == [128 * 1024**2 + 1]


def test_import_polls_without_full_poll_or_r17_evidence_is_rejected(tmp_path):
    source = tmp_path / "TPFanControl.log"
    source.write_bytes(b"[28.11.2026 15:09:47] unrelated log line\n")

    with duckdb.connect() as c:
        h.init(c)
        with pytest.raises(RuntimeError, match="no full polls"):
            h.import_polls(c, source)
        assert c.execute("select count(*) from polls").fetchone() == (0,)
        assert c.execute("select count(*) from r17_rows").fetchone() == (0,)


def test_import_polls_rolls_back_all_runs_when_later_run_fails(tmp_path, monkeypatch):
    def poll(seq, tick, stamp):
        values = dict.fromkeys(h.FIELDS, 0)
        values.update(seq=seq, now=tick, begin_ms=tick - 100, end_ms=tick - 10)
        return (
            f"[{stamp}] EcPair full ".encode()
            + ",".join(str(values[k]) for k in h.FIELDS).encode()
            + b"\n"
        )

    marker = b"[28.11.2026 15:14:02] Port backend: PawnIO test\n"
    source = tmp_path / "TPFanControl.log"
    source.write_bytes(
        poll(1, 84000000, "28.11.2026 15:09:47")
        + marker
        + poll(1, 22843, "28.11.2026 15:14:03")
    )
    calls = []

    def import_run(c, identity, raw, rows, appended=False):
        calls.append((identity, rows[0][0], appended))
        c.execute("insert into import_probe values (?)", [len(calls)])
        if appended:
            raise RuntimeError("later run rejected")

    monkeypatch.setattr(h, "import_poll_run", import_run)

    with duckdb.connect() as c:
        h.init(c)
        c.execute("create table import_probe(v integer)")
        with pytest.raises(RuntimeError, match="later run rejected"):
            h.import_polls(c, source)
        assert c.execute("select count(*) from import_probe").fetchone() == (0,)
        assert c.execute("select count(*) from polls").fetchone() == (0,)

    assert [(seq, appended) for _, seq, appended in calls] == [(1, False), (1, True)]


def test_trace_without_system_loss_record_keeps_loss_unknown(tmp_path, monkeypatch):
    event = dict(
        timestamp="1970-01-01T00:00:01.123456789Z",
        provider_id="test",
        provider_name="Example-Provider",
        event_id=7,
        version=0,
        task=0,
        opcode=0,
        level=0,
        properties={"value": 1},
    )
    trace_fixture(tmp_path, monkeypatch, events=[event])

    with duckdb.connect() as c:
        h.init(c)
        h.import_trace(c, tmp_path)
        assert c.execute(
            "select events_lost,buffers_lost from capture_batches"
        ).fetchall() == [(None, None)]
        assert c.execute(
            "select provider_name,event_id from events"
        ).fetchall() == [("Example-Provider", 7)]
