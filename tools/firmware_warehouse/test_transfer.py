import pytest
from transfer import execute, propagate


def node(space, offset, size=4):
    return {"space": space, "offset": offset, "size": size, "symbol": None}


def reg(offset, size=4):
    return node("register", offset, size)


def const(value, size=4):
    return node("const", value, size)


def op(code, out, *args):
    return (code, out, args)


def mem(addr):
    return op("LOAD", reg(12, 1), node("space_id", None, 8), addr)


def test_partial_register_aliases_and_unknown_load():
    ops = [op("COPY", reg(0), const(0x12345678)),
           op("COPY", reg(1, 1), const(0xAA, 1)), mem(reg(0)),
           op("LOAD", reg(2, 1), node("space_id", None, 8), reg(0)),
           mem(reg(0))]
    out, addresses = execute(ops, {})
    assert addresses == {2: 0x1234AA78, 3: 0x1234AA78, 4: None}
    assert out[0] == 0x78 and out[1] == 0xAA and 2 not in out


def test_modular_arithmetic_and_signed_extension():
    u = node("unique", 16)
    ops = [op("INT_SEXT", u, const(0xFF, 1)),
           op("INT_ADD", reg(0), u, const(2)), mem(reg(0))]
    assert execute(ops, {})[1] == {2: 1}


def test_local_control_and_opaque_ops_are_conservative():
    state = {i: 0 for i in range(8)}
    ops = [op("CBRANCH", None, const(2), const(1, 1)),
           op("COPY", reg(0), const(100)), mem(reg(0))]
    after, addresses = execute(ops, state)
    assert 0 not in after and after[4] == 0 and addresses == {2: None}
    assert execute([op("CALLOTHER", None)], state)[0] == {}


def test_join_removes_disagreeing_values_and_terminates_cycle():
    ops = {0: [], 2: [op("COPY", reg(0), const(42))],
           4: [op("COPY", reg(0), const(43))], 6: [mem(reg(0))]}
    edges = [(0,2,"FALLTHROUGH"),(0,4,"CBRANCH"),(2,6,"FALLTHROUGH"),
             (4,6,"FALLTHROUGH"),(6,0,"BRANCH")]
    states, _ = propagate(ops, edges, {}, 0, {}, max_depth=1)
    assert execute(ops[6], states[((),6)])[1] == {0: None}


def test_direct_and_context_calls_preserve_arguments_not_return():
    ops = {0:[op("COPY",reg(0),const(0x11454))], 2: [op("CALL",None,const(8))],
           4:[mem(reg(0))], 8:[op("CALLIND",None,reg(4))], 10: [mem(reg(0))],
           20:[mem(reg(0))], 22:[mem(reg(0))]}
    edges = [(0,2,"FALLTHROUGH"),(2,8,"CALL"),(2,4,"ASSUMED_CALL_RETURN"),
             (8,10,"ASSUMED_CALL_RETURN")]
    tables = {8:[("stage11",0,20),("stage12",0,22)]}
    states, stops = propagate(ops,edges,tables,0,{},max_depth=2)
    assert execute(ops[4],states[((),4)])[1] == {0:None}
    assert execute(ops[10],states[(("2:8",),10)])[1] == {0:None}
    assert execute(ops[20],states[(("2:8","8:stage11:0:20"),20)])[1] == {0:0x11454}
    assert execute(ops[22],states[(("2:8","8:stage12:0:22"),22)])[1] == {0:0x11454}
    assert not stops


def test_depth_limit_visible():
    ops={0:[op("CALL",None,const(0))]}
    states, stops = propagate(ops,[(0,0,"CALL")],{},0,{},max_depth=0)
    assert list(states) == [((),0)]
    assert stops == {((),0,0,"CALL")}
    with pytest.raises(ValueError):
        propagate(ops,[],{},0,{},max_depth=-1)


def test_materialize_is_context_scoped_and_rejects_mismatched_sources():
    import json

    import duckdb
    from transfer import materialize

    with duckdb.connect() as db:
        db.execute("create table graph_manifest(metadata json)")
        db.execute("insert into graph_manifest values (?)", [json.dumps({"logical_sha256":"g","firmware_sha256":"f","source_logical_sha256":"r"})])
        db.execute("create table dataflow_manifest(metadata json)")
        db.execute("insert into dataflow_manifest values (?)", [json.dumps({"logical_sha256":"d","source_graph_sha256":"bad","source_raw_sha256":"r","firmware_sha256":"f"})])
        db.execute("create table graph_nodes(pc ubigint); insert into graph_nodes values(0),(2)")
        db.execute("create table graph_edges(src ubigint,dst ubigint,kind varchar,status varchar); insert into graph_edges values(0,2,'FALLTHROUGH','IN_SCOPE'),(2,NULL,'RETURN','UNRESOLVED')")
        db.execute("create table graph_context_calls(src ubigint,context varchar,slot integer,dst ubigint)")
        db.execute("create table graph_memory(pc ubigint,op_index integer,kind varchar,target_space varchar,target ubigint,access_bytes integer)")
        db.execute("insert into graph_memory values(0,0,'READ','ram',NULL,1)")
        typ = 'struct(space varchar,"offset" ubigint,size integer,symbol varchar)'
        db.execute(f"create table typed_pcode(pc ubigint,op_index integer,opcode varchar,output {typ},inputs {typ}[])")
        db.execute("insert into typed_pcode values(0,0,'LOAD',?,?),(2,0,'RETURN',NULL,?)",
                   [reg(12,1),[node("space_id",None,8),reg(0)],[reg(4)]])
        scenarios = [{"name":"one","root":0,"entry":[[0,4,0x100]],"evidence":"synthetic"},
                     {"name":"two","root":0,"entry":[[0,4,0x200]],"evidence":"counterfactual"}]
        with pytest.raises(ValueError,match="source"):
            materialize(db, scenarios, max_depth=1)
        db.execute("update dataflow_manifest set metadata=?", [json.dumps({"logical_sha256":"d","source_graph_sha256":"g","source_raw_sha256":"r","firmware_sha256":"f"})])
        receipt=materialize(db,scenarios,max_depth=1)
        assert receipt["counts"]["transfer_memory"]==2
        assert db.sql("select scenario,address from transfer_memory order by scenario").fetchall()==[("one",0x100),("two",0x200)]
        assert db.sql("select scenario,kind,status from transfer_boundaries order by scenario").fetchall()==[
            ("one","RETURN","UNRESOLVED"),("two","RETURN","UNRESOLVED")]
        assert json.loads(db.sql("select metadata from transfer_manifest").fetchone()[0])==receipt


def test_seed_validation_rejects_overlaps_and_wrapping():
    from transfer import seed_bytes

    assert seed_bytes([[4,2,24]]) == {4:24,5:0}
    for invalid in ([[4,1,256]],[[4,2,24],[5,1,0]],[[-1,1,0]],[[4,0,0]]):
        with pytest.raises(ValueError):
            seed_bytes(invalid)


def test_call_control_addresses_do_not_leak_into_data_addresses():
    # Raw-file P-code control address space differs from relocated runtime.
    ops = {0:[op("COPY",reg(32),const(0x10)),op("COPY",reg(50),const(0x20)),
              op("CALL",None,const(8))],8:[mem(reg(32)),mem(reg(50)),mem(reg(4))]}
    states,_=propagate(ops,[(0,8,"CALL")],{},0,{4:1,5:0,6:0,7:0},max_depth=1)
    assert execute(ops[8],states[(("0:8",),8)])[1]=={0:None,1:None,2:1}
