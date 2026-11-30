import json

import duckdb
import pytest
from acpi_summary import summarize
from hardware_warehouse import init


def event(c, sha, ordinal, event_id, properties, *, version=0, provider="c514638f-7723-485b-bcfc-96565d735d4a"):
    c.execute("insert into events(sha,ordinal,timestamp_ns,provider_id,event_id,version,event) values (?,?,?,?,?,?,?)",
              [sha, ordinal, 1000000000+ordinal, provider, event_id, version,
               json.dumps({"properties": properties, "private": "never-export-this"})])


@pytest.fixture
def db():
    with duckdb.connect() as c:
        init(c)
        c.execute("insert into capture_batches values ('old',0,2000000000,0,0,'broad'),('new',0,3000000000,5,0,'narrow'),('empty',0,4000000000,0,0,'narrow')")
        yield c


def test_summary_distinguishes_method_states_and_gpe_fields(db):
    event(db, "new", 1, 7, {"AmlMethodName": r"\_GPE._L6F", "AmlMethodState": 1})
    event(db, "new", 2, 7, {"AmlMethodName": r"\_GPE._L6F", "AmlMethodState": 0})
    event(db, "new", 3, 23, {"AmlMethodName": r"\_GPE._L6F", "Frequency": 100})
    event(db, "new", 4, 2, {"GpeRegister": 9, "UnexpectedEventMap": 4})
    row = summarize(db, 3)["captures"][1]
    assert row["sha"] == "new"
    assert row["events_lost"] == 5
    assert row["duration_ns"] == 3000000000
    assert row["provider_records"] == 4
    assert row["methods"] == [{"name": r"\_GPE._L6F", "starts": 1, "ends": 1, "frequency_records": 1}]
    assert row["unexpected_gpe"] == [{"register": 9, "mask": 4, "records": 1}]
    assert row["unclassified_records"] == 0
    assert "never-export-this" not in json.dumps(row)


def test_no_provider_records_is_not_observed_zero(db):
    row = summarize(db, 1)["captures"][0]
    assert row["sha"] == "empty"
    assert row["provider_records"] == 0
    assert row["methods"] == []
    assert row["unexpected_gpe"] == []
    assert row["unclassified_records"] == 0


def test_unknown_version_bad_name_and_foreign_provider_are_not_interpreted(db):
    event(db, "old", 1, 7, {"AmlMethodName": r"\_GPE._L6F", "AmlMethodState": 1}, version=1)
    event(db, "old", 2, 7, {"AmlMethodName": "user@example.com", "AmlMethodState": 1})
    event(db, "old", 3, 7, {"AmlMethodName": r"\_GPE._L6F", "AmlMethodState": 1}, provider="other")
    event(db, "old", 4, 7, {"AmlMethodName": r"\_GPE._L6F", "AmlMethodState": 99})
    event(db, "old", 5, 2, {"GpeRegister": "bad", "UnexpectedEventMap": 4})
    event(db, "old", 6, 11, {"Temperature": 3000})
    row = summarize(db, 3)["captures"][2]
    assert row["provider_records"] == 5
    assert row["unclassified_records"] == 5
    assert row["methods"] == []
    assert row["unexpected_gpe"] == []


@pytest.mark.parametrize("value", [0, 65, True, 1.5])
def test_capture_limit_is_bounded(db, value):
    with pytest.raises(ValueError):
        summarize(db, value)


def test_cli_reads_existing_database_without_changing_it(tmp_path, monkeypatch, capsys):
    import sys

    from acpi_summary import main

    path = tmp_path / "hardware.duckdb"
    with duckdb.connect(str(path)) as c:
        init(c)
        c.execute("insert into capture_batches values ('trace',100,200,0,0,'narrow')")
        event(c, "trace", 1, 2, {"GpeRegister": 9, "UnexpectedEventMap": 4})
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["acpi_summary.py", str(path), "--limit", "1"])
    main()
    report = json.loads(capsys.readouterr().out)
    assert report["captures"][0]["unexpected_gpe"] == [{"register": 9, "mask": 4, "records": 1}]
    assert path.read_bytes() == before


def test_empty_database_has_no_capture(db):
    db.execute("delete from capture_batches")
    assert summarize(db) == {"schema": 1, "captures": []}
