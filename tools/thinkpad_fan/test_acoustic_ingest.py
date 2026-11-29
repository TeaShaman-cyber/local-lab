import json

import acoustic_ingest as a
import duckdb
import pytest


def fixture(folder, schema=2, start=1795948430599729500):
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / f"trace-{start}.json"
    base = dict(schema=schema, first_utc_ns=start, sample_rate=48000, sample_count=48000 * 15)
    if schema == 2:
        base.update(
            bands_hz=[25, 1000, 4000, 8000, 12000, 16000],
            seconds=[
                [i, [-40, -50, -60, -70, -80], [[5000, -70, 12], [9574, -80, 20], [14000, -90, 8]]] for i in range(15)
            ],
            gap_ns=0,
        )
    else:
        base.update(
            band_edges_hz=[25, 300, 1000, 3500, 8000],
            band_seconds=[dict(second=i, median_dbfs=[-40, -50, -60, -70]) for i in range(2, 14)],
            stable_peaks=[dict(frequency_hz=170, level_dbfs=-60, prominence_db=12)],
        )
    p.write_text(json.dumps(base))
    return p


def test_disabled_does_not_create_schema(tmp_path):
    with duckdb.connect() as c:
        assert a.import_optional(c, tmp_path) == (0, 0)
        assert c.execute("show tables").fetchall() == []


def test_two_schemas_replay_and_disabled_history(tmp_path):
    fixture(tmp_path / "acoustic-high-duty")
    fixture(tmp_path / "acoustic-periodic/records", 1, 1795948400000000000)
    flag = tmp_path / "acoustic-import.enabled"
    flag.touch()
    with duckdb.connect() as c:
        assert a.import_optional(c, tmp_path) == (2, 0)
        assert a.import_optional(c, tmp_path) == (0, 0)
        assert c.execute("select schema_version,count(*) from acoustic_seconds group by 1 order by 1").fetchall() == [
            (1, 12),
            (2, 15),
        ]
        assert c.execute("select tones[2][1] from acoustic_seconds where schema_version=2 limit 1").fetchone() == (
            9574.0,
        )
        flag.unlink()
        assert a.import_optional(c, tmp_path) == (0, 0)
        assert c.execute("select count(*) from acoustic_captures").fetchone() == (2,)


def test_bad_file_and_conflict_do_not_block_good(tmp_path):
    (tmp_path / "acoustic-import.enabled").touch()
    p = fixture(tmp_path / "acoustic-high-duty")
    bad = fixture(p.parent, start=1795948500000000000)
    bad.write_text('{"schema":2}')
    with duckdb.connect() as c:
        assert a.import_optional(c, tmp_path) == (1, 1)
        obj = json.loads(p.read_text())
        obj["seconds"][0][1][0] = -41
        p.write_text(json.dumps(obj))
        assert a.import_optional(c, tmp_path) == (0, 2)
        assert c.execute("select count(*) from acoustic_seconds").fetchone() == (15,)


@pytest.mark.parametrize("bad", ["nan", "duplicate", "raw", "bad_tone", "wrong_clock"])
def test_reject_bad_payload(tmp_path, bad):
    p = fixture(tmp_path)
    obj = json.loads(p.read_text())
    if bad == "nan":
        obj["seconds"][0][1][0] = float("nan")
    elif bad == "duplicate":
        obj["seconds"][1][0] = 0
    elif bad == "raw":
        obj["audio"] = [0.1]
    elif bad == "bad_tone":
        obj["seconds"][0][2][1][0] = 20000
    else:
        obj["first_utc_ns"] += 1
    p.write_text(json.dumps(obj))
    with pytest.raises(ValueError):
        a.parse(p, 2)


def test_import_transaction_rollback_preserves_core(tmp_path):
    (tmp_path / "acoustic-import.enabled").touch()
    fixture(tmp_path / "acoustic-high-duty")
    with duckdb.connect() as c:
        c.execute("create table core(v int)")
        c.execute("insert into core values (42)")
        a.init(c)
        c.execute("drop table acoustic_seconds")
        c.execute("create table acoustic_seconds(v int)")
        with pytest.raises(duckdb.Error):
            a.import_optional(c, tmp_path)
        assert c.execute("select count(*) from acoustic_captures").fetchone() == (0,)
        assert c.execute("select v from core").fetchone() == (42,)
        c.execute("insert into core values (43)")


def test_legacy_partial_final_second_is_not_lost(tmp_path):
    p = fixture(tmp_path, 1)
    obj = json.loads(p.read_text())
    obj["sample_count"] = 719040
    obj["band_seconds"].append(dict(second=14, median_dbfs=[-40, -50, -60, -70]))
    p.write_text(json.dumps(obj))
    _, rows = a.parse(p, 1)
    assert rows[-1][2] == 14


@pytest.mark.parametrize("schema", [1, 2])
def test_parse_preserves_record_and_ordered_rows(tmp_path, schema):
    import hashlib

    p = fixture(tmp_path, schema)
    raw = p.read_bytes()
    record, rows = a.parse(p, schema)
    t = 1795948430599729500
    assert record == (
        schema, t, hashlib.sha256(raw).hexdigest(), 48000, 720000,
        None if schema == 1 else 0, a.EDGES[schema],
        [[170.0, -60.0, 12.0]] if schema == 1 else [], len(raw),
        p.stat().st_mtime_ns,
    )
    expected = range(2, 14) if schema == 1 else range(15)
    assert [r[:4] for r in rows] == [(schema, t, i, t + i * a.NS) for i in expected]


@pytest.mark.parametrize("case", ["gap", "incomplete", "noncontiguous", "bands", "too_many_peaks"])
def test_parse_rejects_schema_boundaries(tmp_path, case):
    version = 1 if case == "too_many_peaks" else 2
    p = fixture(tmp_path, version)
    v = json.loads(p.read_text())
    if case == "gap":
        v["gap_ns"] = 2**63
    elif case == "incomplete":
        v["seconds"].pop()
    elif case == "noncontiguous":
        v["seconds"].pop(1)
    elif case == "bands":
        v["seconds"][0][1].pop()
    else:
        v["stable_peaks"] *= 33
    p.write_text(json.dumps(v))
    with pytest.raises(ValueError):
        a.parse(p, version)


@pytest.mark.parametrize("schema", [1, 2])
def test_seconds_ordering_and_normalization(tmp_path, schema):
    p = fixture(tmp_path, schema)
    v = json.loads(p.read_text())
    if schema == 1:
        v["band_seconds"] = [v["band_seconds"][0], v["band_seconds"][-1]]
        p.write_text(json.dumps(v))
        _, rows = a.parse(p, schema)
        assert [r[2] for r in rows] == [2, 13]
        assert rows[0][4:] == ([-40.0, -50.0, -60.0, -70.0], [])
        v["band_seconds"].reverse()
    else:
        _, rows = a.parse(p, schema)
        assert rows[0][4:] == (
            [-40.0, -50.0, -60.0, -70.0, -80.0],
            [[5000.0, -70.0, 12.0], [9574.0, -80.0, 20.0], [14000.0, -90.0, 8.0]],
        )
        v["seconds"][0], v["seconds"][1] = v["seconds"][1], v["seconds"][0]
    p.write_text(json.dumps(v))
    with pytest.raises(ValueError, match="seconds not ordered/contiguous"):
        a.parse(p, schema)
