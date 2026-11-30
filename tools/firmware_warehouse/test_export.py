import json

import duckdb
import pytest
from firmware_export import build, decode, edge, varnode


class Space:
    name = "const"


class V:
    space = Space()
    size = 8

    def __init__(self, offset):
        self.offset = offset

    def getSpaceFromConst(self):
        return type("Ram", (), {"name": "ram"})()


def test_process_pointer_is_not_persisted():
    assert varnode(V(123456), "LOAD", 0) == varnode(V(999), "LOAD", 0)
    assert varnode(V(123456), "LOAD", 0)["symbol"] == "ram"


def test_internal_pcode_branch_not_machine_edge():
    assert edge("BRANCH", [{"space": "const", "offset": "2"}]) is None


def test_dynamic_memory_is_not_a_known_address():
    e = edge("STORE", [{"symbol": "ram"}, {"space": "unique", "offset": "7"}])
    assert e == ("WRITE", "ram", None)


def test_typed_memory_and_flow_edges():
    assert edge("LOAD", [{"symbol": "ram"}, {"space": "const", "offset": "12"}]) == ("READ", "ram", 12)
    assert edge("CALL", [{"space": "ram", "offset": "16"}]) == ("CALL", "raw_code", 16)


def test_real_decoder_and_snapshot(tmp_path):
    firmware = bytes(12)
    decoded = list(decode(firmware))
    assert len(decoded) == 6
    assert [row[0]["pc"] for row in decoded] == list(range(0, 12, 2))
    first = build(firmware, tmp_path, "one")
    second = build(firmware, tmp_path, "two")
    assert first["logical_sha256"] == second["logical_sha256"]
    with duckdb.connect(str(tmp_path / "one" / "firmware.duckdb"), read_only=True) as db:
        assert db.sql("select count(*) from instructions").fetchone()[0] == 6
        assert db.sql("select count(*) from instructions where status='DECODED' and pc+length>12").fetchone()[0] == 0
    assert json.loads((tmp_path / "one" / "manifest.json").read_text()) == first
    with pytest.raises(FileExistsError):
        build(firmware, tmp_path, "one")


def test_snapshot_provenance_and_graph_views(tmp_path):
    result = build(bytes(12), tmp_path, "out")
    assert len(result["exporter_sha256"]) == len(result["sleigh_sha256"]) == 64
    with duckdb.connect(str(tmp_path / "out" / "firmware.duckdb"), read_only=True) as db:
        assert db.sql("select count(*) from candidate_steps where kind='NEXT_CANDIDATE'").fetchone()[0] > 0
        assert db.sql("select count(*) from shared_memory").fetchone()[0] >= 0


def test_shared_memory_detects_overlap_not_adjacent(tmp_path):
    build(bytes(12), tmp_path, "out")
    with duckdb.connect(str(tmp_path / "out" / "firmware.duckdb")) as db:
        db.execute("delete from edges")
        db.execute("""insert into edges values
            (10,0,'WRITE','ram',100,2),
            (20,0,'READ','ram',101,1),
            (30,0,'READ','ram',102,1),
            (40,0,'READ','other',101,1),
            (50,0,'READ','ram',NULL,1)""")
        assert db.sql("select writer,reader,overlap_start,overlap_end_exclusive from shared_memory").fetchall() == [(10,20,101,102)]


def test_workspace_rejects_escape_and_symlink(tmp_path):
    from firmware_export import read_firmware, validate_output_name

    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"private")
    (root / "link.bin").symlink_to(outside)
    for name in ("../outside.bin", str(outside), "link.bin"):
        with pytest.raises(ValueError):
            read_firmware(root, name)
    for name in ("..", "../outside", "/tmp/output", "a/b", "a\\b", ""):
        with pytest.raises(ValueError):
            validate_output_name(name)
    assert outside.read_bytes() == b"private"


def test_failed_build_does_not_remove_existing_files(tmp_path):
    from firmware_export import build

    existing = tmp_path / "existing"
    existing.mkdir()
    (existing / "keep").write_text("unchanged")
    with pytest.raises(FileExistsError):
        build(bytes(12), tmp_path, "existing")
    assert (existing / "keep").read_text() == "unchanged"


def test_extraction_failure_leaves_no_output(tmp_path, monkeypatch):
    import firmware_export

    def fail(*args):
        raise RuntimeError("synthetic extraction failure")

    monkeypatch.setattr(firmware_export, "extract", fail)
    with pytest.raises(RuntimeError, match="synthetic extraction failure"):
        build(bytes(12), tmp_path, "out")
    assert list(tmp_path.iterdir()) == []


def test_read_firmware_from_private_workspace(tmp_path):
    from firmware_export import read_firmware

    (tmp_path / "input.bin").write_bytes(b"synthetic")
    assert read_firmware(tmp_path, "input.bin") == b"synthetic"


def test_nonzero_candidate_address_uses_only_its_window(monkeypatch):
    import firmware_export
    import pypcode

    real = pypcode.Context
    calls = []

    class RecordingContext:
        def __init__(self, language):
            self.ctx = real(language)

        def disassemble(self, data, **kwargs):
            calls.append((len(data), kwargs["base_address"], kwargs.get("offset", 0)))
            return self.ctx.disassemble(data, **kwargs)

        def translate(self, data, **kwargs):
            calls.append((len(data), kwargs["base_address"], kwargs.get("offset", 0)))
            return self.ctx.translate(data, **kwargs)

    monkeypatch.setattr(firmware_export.pypcode, "Context", RecordingContext)
    list(decode(bytes(12)))
    assert calls
    assert all(n <= 6 and offset == 0 for n, pc, offset in calls)
    assert any(pc == 4 for n, pc, offset in calls)
