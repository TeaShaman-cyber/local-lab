import pytest
from seed_graph import flow, resolve_table, walk


def op(code, space="ram", address=0, size=4):
    return (code, {"space": space, "offset": str(address), "size": size})


def test_unconditional_and_return_do_not_fall_through():
    assert flow(10, 2, [op("BRANCH", address=20)]) == {(20, "BRANCH")}
    assert flow(10, 2, [op("RETURN", "register")]) == {(None, "RETURN")}


def test_conditional_and_call_continuations_are_distinct():
    assert flow(10, 2, [op("CBRANCH", address=20)]) == {(20, "CBRANCH"), (12, "FALLTHROUGH")}
    assert flow(10, 2, [op("CALL", address=20)]) == {(20, "CALL"), (12, "ASSUMED_CALL_RETURN")}
    assert flow(10, 2, [op("CALLIND", "register")]) == {(None, "CALLIND"), (12, "ASSUMED_CALL_RETURN")}


def test_local_pcode_branches_are_not_machine_addresses():
    ops = [op("CBRANCH", "const", 2), op("BRANCH", address=30), op("BRANCH", address=40)]
    assert flow(10, 2, ops) == {(30, "BRANCH"), (40, "BRANCH")}
    assert flow(10, 2, [op("BRANCH", "const", 0)]) == set()
    with pytest.raises(ValueError):
        flow(10, 2, [op("BRANCH", "const", 7)])


def test_table_pointer_relocation_and_rejection():
    data = bytes.fromhex("0800000009000000")
    assert resolve_table(data, 0, 2, 8, {8, 10}) == [(0, 8), (1, 10)]
    with pytest.raises(ValueError):
        resolve_table(data, 0, 2, 8, {8})
    with pytest.raises(ValueError):
        resolve_table(data, 0, 3, 8, {8, 10})


def test_walk_stops_at_scope_and_reports_unknown():
    ins = {0: (2, [op("CALL", address=8)]), 2: (2, [op("BRANCHIND", "register")]), 8: (2, [op("RETURN", "register")])}
    nodes, edges = walk(ins, [0], [(0, 4)], {})
    assert nodes == {0, 2}
    assert (0, 8, "CALL", "OUTSIDE_SCOPE", None) in edges
    assert (2, None, "BRANCHIND", "UNRESOLVED", None) in edges


def test_table_slots_retained_and_unreachable_overlap_excluded():
    ins = {0: (4, [op("BRANCHIND", "register")]), 2: (2, []), 4: (2, [op("RETURN", "register")])}
    nodes, edges = walk(ins, [0], [(0, 6)], {0: [(0, 4), (1, 4)]})
    assert nodes == {0, 4}
    assert (0, 4, "TABLE_CANDIDATE", "IN_SCOPE", 0) in edges
    assert (0, 4, "TABLE_CANDIDATE", "IN_SCOPE", 1) in edges
    assert (0, None, "BRANCHIND", "UNRESOLVED", None) in edges


def test_materialized_graph_retains_provenance(tmp_path):
    import json

    import duckdb
    from firmware_export import build
    from seed_graph import materialize

    data = bytes(12)
    manifest = build(data, tmp_path, "input")
    spec = {"ranges": [[0, 12]], "roots": [{"pc": 0, "evidence": "synthetic seed"}], "tables": []}
    with duckdb.connect(str(tmp_path / "input" / "firmware.duckdb"), read_only=True) as source:
        with duckdb.connect() as target:
            receipt = materialize(source, target, data, spec)
            assert receipt["source_logical_sha256"] == manifest["logical_sha256"]
            assert target.sql("select count(*) from graph_nodes where pc=0").fetchone()[0] == 1
            assert target.sql("select evidence from graph_roots").fetchone()[0] == "synthetic seed"
            assert json.loads(target.sql("select metadata from graph_manifest").fetchone()[0]) == receipt
        with duckdb.connect() as target:
            with pytest.raises(ValueError, match="firmware SHA"):
                materialize(source, target, b"wrong", spec)
            assert target.sql("show tables").fetchall() == []


def test_nullable_context_table_preserves_null_slot():
    data = bytes.fromhex("0800000000000000")
    assert resolve_table(data, 0, 2, 8, {8}, nullable=True) == [(0, 8), (1, None)]
    with pytest.raises(ValueError):
        resolve_table(data, 0, 2, 8, {8})


def test_contextual_calls_do_not_become_unconditional_flow():
    import hashlib
    import json

    import duckdb
    from seed_graph import materialize

    data = bytes.fromhex("000000000000000004000000000000000500000000000000")
    with duckdb.connect() as source, duckdb.connect() as target:
        manifest = {"firmware_sha256": hashlib.sha256(data).hexdigest(),
                    "logical_sha256": "synthetic", "address_domain": "raw_byte_offset"}
        source.execute("create table manifest as select ?::json metadata", [json.dumps(manifest)])
        source.execute("create table instructions(pc ubigint,length integer,status varchar)")
        source.execute("insert into instructions values (0,2,'DECODED'),(2,2,'DECODED'),(8,2,'DECODED'),(10,2,'DECODED')")
        source.execute("create table pcode_ops(pc ubigint,op_index integer,opcode varchar,inputs json)")
        source.executemany("insert into pcode_ops values (?,0,?,?)", [
            (0, "CALLIND", '[{"space":"register","offset":"0","size":4}]'),
            (2, "RETURN", '[{"space":"register","offset":"0","size":4}]'),
        ])
        source.execute("create table edges(pc ubigint,op_index integer,kind varchar,target_space varchar,target ubigint,access_bytes integer)")
        spec = {"ranges": [[0, 12]], "roots": [{"pc": 0, "evidence": "synthetic"}], "tables": [],
                "call_tables": [{"pc": 0, "offset": offset, "count": 2, "relocation": 0,
                                 "context": ctx, "evidence": "synthetic"}
                                for offset, ctx in [(8, "one"), (16, "two")]]}
        materialize(source, target, data, spec)
        assert target.sql("select pc from graph_nodes order by pc").fetchall() == [(0,), (2,)]
        assert target.sql("select context,slot,dst from graph_context_calls order by context,slot").fetchall() == [
            ("one", 0, 8), ("one", 1, None), ("two", 0, 10), ("two", 1, None)]
        assert target.sql("select dst,status from graph_edges where kind='CALLIND'").fetchall() == [(None, "UNRESOLVED")]
