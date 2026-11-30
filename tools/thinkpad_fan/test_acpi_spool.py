import json

import pytest
from acpi_spool import publish

SHA = "a"*64


@pytest.fixture(autouse=True)
def profile_paths(tmp_path, monkeypatch):
    import acpi_spool
    monkeypatch.setattr(acpi_spool, "PROFILE_PATHS", {name: (tmp_path/"db.duckdb", tmp_path) for name in acpi_spool.PLATFORMS})


def capture(**changes):
    return {"sha": SHA, "started_ns": 1795996800000000000, "ended_ns": 1795996830000000000,
            "duration_ns": 30000000000, "events_lost": 0, "buffers_lost": 0,
            "mode": "circular16MiB", "provider_records": 3, "unclassified_records": 0,
            "methods": [{"name": r"\_GPE._L6F", "starts": 1, "ends": 1, "frequency_records": 1}],
            "unexpected_gpe": [], **changes}


def test_spool_is_idempotent_per_platform_and_capture(tmp_path):
    report = {"schema": 1, "captures": [capture()]}
    assert publish("l14", report) == 1
    assert publish("l14", report) == 0
    assert publish("e490", report) == 1
    rows = [json.loads(p.read_text()) for p in tmp_path.glob("acpi-*.jsonl")]
    assert {row["platform"] for row in rows} == {"l14", "e490"}
    assert all(row["l6f_starts"] == 1 for row in rows)
    assert all(row["sha"] == SHA for row in rows)


def test_conflicting_capture_does_not_replace_published_row(tmp_path):
    publish("l14", {"schema": 1, "captures": [capture()]})
    p = next(tmp_path.glob("*.jsonl"))
    before = p.read_bytes()
    with pytest.raises(ValueError, match="conflicting"):
        publish("l14", {"schema": 1, "captures": [capture(events_lost=3)]})
    assert p.read_bytes() == before


def test_partial_line_is_not_extended(tmp_path):
    publish("l14", {"schema": 1, "captures": [capture()]})
    p = next(tmp_path.glob("*.jsonl"))
    p.write_bytes(p.read_bytes()+b'{"partial":')
    before = p.read_bytes()
    with pytest.raises(ValueError, match="partial"):
        publish("l14", {"schema": 1, "captures": [capture()]})
    assert p.read_bytes() == before


def test_no_provider_coverage_distinguishes_missing_from_zero(tmp_path):
    publish("e490", {"schema": 1, "captures": [capture(provider_records=0, methods=[])]})
    row = json.loads(next(tmp_path.glob("*.jsonl")).read_text())
    assert row["l6f_starts"] is None
    assert row["gpe9_mask4_records"] is None


def test_capacity_does_not_delete_or_truncate(tmp_path, monkeypatch):
    import acpi_spool
    monkeypatch.setattr(acpi_spool, "MAX_SPOOL_BYTES", 1)
    with pytest.raises(RuntimeError, match="budget"):
        publish("l14", {"schema": 1, "captures": [capture()]})
    assert not list(tmp_path.glob("*.jsonl"))


def test_invalid_platform_and_capture_identity_are_rejected(tmp_path):
    with pytest.raises(ValueError):
        publish("../bad", {"schema": 1, "captures": []})
    with pytest.raises(ValueError):
        publish("l14", {"schema": 1, "captures": [capture(sha="../bad")]})
    assert not list(tmp_path.glob("*.jsonl"))


def test_cli_exports_database_without_modification(tmp_path, monkeypatch, capsys):
    import sys

    import duckdb
    from acpi_spool import main
    from hardware_warehouse import init

    path = tmp_path/"db.duckdb"
    with duckdb.connect(str(path)) as c:
        init(c)
        c.execute("insert into capture_batches values (?,100,200,0,0,'narrow')", [SHA])
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["acpi_spool.py", "l14"])
    main()
    assert json.loads(capsys.readouterr().out) == {"published": 1, "captures": 1}
    assert path.read_bytes() == before


def test_gpe_aggregation_retains_missing_vs_observed_other_map(tmp_path):
    report = {"schema": 1, "captures": [capture(methods=[], unexpected_gpe=[{"register": 13, "mask": 32, "records": 8}])]}
    publish("l14", report)
    row = json.loads(next(tmp_path.glob("*.jsonl")).read_text())
    assert row["l6f_starts"] is None
    assert row["gpe9_mask4_records"] == 0
    assert row["unexpected_gpe"] == report["captures"][0]["unexpected_gpe"]


def test_spool_projection_does_not_export_future_payload_fields(tmp_path):
    report = {"schema": 1, "captures": [capture(private="secret", mode="private-path", methods=[{"name": r"\_GPE._L6F", "starts": 1, "ends": 1, "frequency_records": 1, "private": "secret"}])]}
    publish("l14", report)
    data = next(tmp_path.glob("*.jsonl")).read_text()
    assert "secret" not in data and "private" not in data
    assert json.loads(data)["mode"] is None


def test_existing_oversize_file_is_preserved(tmp_path, monkeypatch):
    import acpi_spool
    report = {"schema": 1, "captures": [capture()]}
    publish("l14", report)
    p = next(tmp_path.glob("*.jsonl"))
    before = p.read_bytes()
    monkeypatch.setattr(acpi_spool, "MAX_FILE_BYTES", 1)
    with pytest.raises(RuntimeError, match="budget"):
        publish("l14", report)
    assert p.read_bytes() == before


def test_cli_rejects_arbitrary_paths(monkeypatch):
    import sys

    from acpi_spool import main
    monkeypatch.setattr(sys, "argv", ["acpi_spool.py", "l14", "../outside"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
