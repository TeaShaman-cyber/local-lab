import duckdb
from dataflow import local_forms, preservation


def v(space, offset, size=4):
    return dict(space=space, offset=offset, size=size, symbol=None)


def test_constant_and_entry_register_expression():
    r, u, c = v("register", 4), v("unique", 16), v("const", 30, 2)
    t = v("unique", 20)
    ops = [(0,"INT_ZEXT",u,[c]),(1,"INT_ADD",t,[r,u]),
           (2,"LOAD",v("register", 0, 2),[v("space_id",None,8),t])]
    assert local_forms(ops)[2] == (4,4,30,4)


def test_partial_register_write_invalidates_base():
    r = v("register",4)
    ops = [(0,"COPY",v("register",5,1),[v("const",3,1)]),
           (1,"LOAD",v("register",0,2),[v("space_id",None,8),r])]
    assert local_forms(ops)[1] is None


def test_width_wrap_and_opaque_ops():
    u = v("unique",16,1)
    ops = [(0,"INT_ADD",u,[v("const",255,1),v("const",2,1)]),
           (1,"LOAD",v("register",0,1),[v("space_id",None,8),u])]
    assert local_forms(ops)[1] == (None,None,1,1)
    assert local_forms([(0,"CALLOTHER",None,[]),*[(i+1,op,out,args) for i,op,out,args in ops]])[2] is None


def test_branch_never_treated_as_linear():
    r = v("register",4)
    ops = [(0,"CBRANCH",None,[v("const",2),v("register",0,1)]),
           (1,"LOAD",v("register",0,1),[v("space_id",None,8),r])]
    assert local_forms(ops)[1] is None


def test_preservation_diamond_cycle_and_call_return():
    with duckdb.connect() as db:
        db.execute("create table roots(pc ubigint); insert into roots values(0)")
        db.execute("create table edges(src ubigint,dst ubigint,kind varchar,status varchar)")
        db.executemany("insert into edges values (?, ?, ?, 'IN_SCOPE')",
                       [(0,2,"FALLTHROUGH"),(0,4,"CBRANCH"),(2,6,"FALLTHROUGH"),
                        (4,6,"FALLTHROUGH"),(6,0,"BRANCH"),
                        (6,8,"CALL"),(6,10,"ASSUMED_CALL_RETURN")])
        db.execute("create table kills(pc ubigint,reg ubigint,width integer); insert into kills values(4,4,4)")
        db.execute("create table registers(reg ubigint,width integer); insert into registers values(4,4)")
        rows = {(root,pc,reg,width): ok for root,pc,reg,width,ok in preservation(db)}
        assert rows[(0,2,4,4)] is False  # loop can revisit after clobber
        assert rows[(0,6,4,4)] is False
        assert rows[(0,10,4,4)] is False
        assert (0,8,4,4) not in rows


def test_preservation_positive_path():
    with duckdb.connect() as db:
        db.execute("create table roots(pc ubigint); insert into roots values(0)")
        db.execute("create table edges(src ubigint,dst ubigint,kind varchar,status varchar); insert into edges values (0,2,'FALLTHROUGH','IN_SCOPE')")
        db.execute("create table kills(pc ubigint,reg ubigint,width integer)")
        db.execute("create table registers(reg ubigint,width integer); insert into registers values(4,4)")
        assert preservation(db) == [(0,0,4,4,True),(0,2,4,4,True)]


def test_typed_projection_optional_symbol_and_malformed_offset():
    import pytest
    from dataflow import TYPED_OPS

    with duckdb.connect() as db:
        db.execute("create table graph_nodes(pc ubigint); insert into graph_nodes values(0)")
        db.execute("create table raw_ops(pc ubigint, op_index integer, opcode varchar, output json, inputs json)")
        db.execute("insert into raw_ops values (0,0,'LOAD',NULL,?)",
                   ['[{"space":"space_id","symbol":"ram","size":8},{"space":"register","offset":"4","size":4}]'])
        result = db.execute(TYPED_OPS).fetchone()
        assert result[3] is None
        assert result[4] == [dict(space="space_id",offset=None,size=8,symbol="ram"),
                             dict(space="register",offset=4,size=4,symbol=None)]
        db.execute("update raw_ops set inputs=?", ['[{"space":"register","offset":"invalid","size":4}]'])
        with pytest.raises(duckdb.ConversionException):
            db.execute(TYPED_OPS).fetchall()


def test_scc_separates_calls_and_keeps_isolated_nodes():
    from dataflow import components

    with duckdb.connect() as db:
        db.execute("create table graph_nodes(pc ubigint); insert into graph_nodes values(0),(2),(4),(6),(8)")
        db.execute("create table edges(src ubigint,dst ubigint,kind varchar,status varchar)")
        db.executemany("insert into edges values (?, ?, ?, 'IN_SCOPE')",
                       [(0,2,"FALLTHROUGH"),(2,0,"BRANCH"),(2,4,"FALLTHROUGH"),
                        (4,0,"CALL"),(4,6,"ASSUMED_CALL_RETURN")])
        assert components(db) == [(0,0),(2,0),(4,4),(6,6),(8,8)]


def test_materialization_binds_source_and_preserves_context(tmp_path):
    import json

    import pytest
    from dataflow import materialize

    with duckdb.connect() as db:
        db.execute("create table raw_manifest(metadata json)")
        db.execute("insert into raw_manifest values (?)", [json.dumps({"logical_sha256":"a","firmware_sha256":"f"})])
        db.execute("create table graph_manifest(metadata json)")
        db.execute("insert into graph_manifest values (?)", [json.dumps({"logical_sha256":"b","source_logical_sha256":"a","firmware_sha256":"f"})])
        db.execute("create table graph_nodes(pc ubigint); insert into graph_nodes values(0),(2)")
        db.execute("create table roots(pc ubigint); insert into roots values(0),(2)")
        db.execute("create table edges(src ubigint,dst ubigint,kind varchar,status varchar); insert into edges values(0,2,'FALLTHROUGH','IN_SCOPE')")
        db.execute("create table graph_memory(pc ubigint,op_index integer,kind varchar,target_space varchar,target ubigint,access_bytes integer)")
        db.execute("insert into graph_memory values(0,0,'WRITE','ram',NULL,1),(2,0,'READ','ram',NULL,1)")
        db.execute("create table raw_ops(pc ubigint,op_index integer,opcode varchar,output json,inputs json)")
        space = {"space":"space_id","symbol":"ram","size":8}
        reg = {"space":"register","offset":"4","size":4}
        val = {"space":"const","offset":"1","size":1}
        db.executemany("insert into raw_ops values (?,?,?,?,?)", [
            (0,0,"STORE",None,json.dumps([space,reg,val])),
            (2,0,"LOAD",json.dumps({"space":"register","offset":"0","size":1}),json.dumps([space,reg]))])
        db.execute("update graph_manifest set metadata=?", [json.dumps({"logical_sha256":"b","source_logical_sha256":"wrong","firmware_sha256":"f"})])
        with pytest.raises(ValueError,match="source"):
            materialize(db)
        db.execute("update graph_manifest set metadata=?", [json.dumps({"logical_sha256":"b","source_logical_sha256":"a","firmware_sha256":"f"})])
        result = materialize(db)
        assert result["source_graph_sha256"] == "b"
        assert result["counts"]["address_forms"] == 2
        # The second root alone does not establish a shared entry base with the writer.
        assert db.sql("select root,writer,reader from same_entry_address").fetchall() == [(0,0,2)]
        assert db.sql("select typeof(inputs) from typed_pcode limit 1").fetchone()[0].startswith("STRUCT")
        assert json.loads(db.sql("select metadata from dataflow_manifest").fetchone()[0]) == result
