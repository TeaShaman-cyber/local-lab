"""Conservative affine address forms and entry-register preservation on a scoped graph."""
import hashlib
import json
from collections import defaultdict
from pathlib import Path

# Expression: entry register offset, width, modular displacement, result width.
CONTROL = {"BRANCH", "CBRANCH", "BRANCHIND", "CALL", "CALLIND", "RETURN", "CALLOTHER"}

def typed_node(node):
    # JSON fields offset and symbol are mutually optional. Cast present
    # numbers explicitly so malformed values cannot silently become unknown.
    return f"""struct_pack(
        space := json_extract_string({node}, '$.space'),
        "offset" := CAST(json_extract_string({node}, '$.offset') AS UBIGINT),
        size := CAST(json_extract_string({node}, '$.size') AS INTEGER),
        symbol := json_extract_string({node}, '$.symbol'))"""


TYPED_OPS = f"""
SELECT p.pc,p.op_index,p.opcode,
       CASE WHEN p.output IS NULL OR json_type(p.output)='NULL' THEN NULL
            ELSE {typed_node("p.output")} END AS output,
       list_transform(CAST(p.inputs AS JSON[]), lambda n: {typed_node("n")}) AS inputs
FROM raw_ops p JOIN graph_nodes n USING(pc)
"""


def validate_node(node):
    if node is None:
        return
    if not node["space"] or node["size"] is None or node["size"] <= 0:
        raise ValueError("invalid varnode space or size")
    if node["space"] in ("space_id", "userop_id"):
        if not node["symbol"]:
            raise ValueError("missing varnode symbol")
    elif node["offset"] is None:
        raise ValueError("missing varnode offset")


def key(node):
    if node is None or node["space"] not in ("register", "unique"):
        return None
    return (node["space"], node["offset"], node["size"])


def overlaps(a, b):
    return a[0] == b[0] and a[1] < b[1] + b[2] and b[1] < a[1] + a[2]


def constant(value, width):
    return (None, None, value % (1 << (8 * width)), width)


def expression(opcode, output, args):
    if output is None or not 1 <= output["size"] <= 8:
        return None
    width = output["size"]
    if opcode == "COPY" and len(args) == 1 and args[0] and args[0][3] == width:
        return args[0]
    if opcode in ("INT_ZEXT", "INT_SEXT") and len(args) == 1 and args[0]:
        base, _, value, old_width = args[0]
        if base is not None or old_width > width:
            return None
        if opcode == "INT_SEXT" and value >= 1 << (8 * old_width - 1):
            value -= 1 << (8 * old_width)
        return constant(value, width)
    if opcode not in ("INT_ADD", "INT_SUB") or len(args) != 2 or not all(args):
        return None
    left, right = args
    if left[3] != width or right[3] != width:
        return None
    if opcode == "INT_ADD" and left[0] is None:
        left, right = right, left
    if right[0] is not None:
        return None
    delta = (left[2] + (right[2] if opcode == "INT_ADD" else -right[2])) % (1 << (8 * width))
    return (left[0], left[1], delta, width)


def local_forms(ops):
    """Only straight-line intra-instruction P-code; unknowns remain unknown."""
    if any(op in CONTROL for _, op, _, _ in ops):
        return {i: None for i, op, _, _ in ops if op in ("LOAD", "STORE")}
    values, writes, forms = {}, [], {}

    def read(node):
        if node is None or not 1 <= node["size"] <= 8:
            return None
        if node["space"] == "const":
            return constant(node["offset"], node["size"])
        k = key(node)
        if k is None:
            return None
        if k in values:
            return values[k]
        if k[0] == "register" and not any(overlaps(k, w) for w in writes):
            return (k[1], k[2], 0, k[2])
        return None

    for idx, opcode, output, inputs in ops:
        if opcode in ("LOAD", "STORE"):
            forms[idx] = read(inputs[1])
        out = key(output)
        if out is not None:
            value = expression(opcode, output, [read(n) for n in inputs])
            values = {k: v for k, v in values.items() if not overlaps(k, out)}
            writes.append(out)
            values[out] = value
    return forms


PRESERVATION_SQL = """
WITH RECURSIVE reach(root,pc,reg,width,dirty) AS (
    SELECT r.pc,r.pc,b.reg,b.width,false FROM roots r CROSS JOIN registers b
    UNION
    SELECT r.root,e.dst,r.reg,r.width,
           r.dirty OR e.kind='ASSUMED_CALL_RETURN' OR k.pc IS NOT NULL
    FROM reach r JOIN edges e ON e.src=r.pc
    LEFT JOIN kills k ON k.pc=r.pc AND k.reg=r.reg AND k.width=r.width
    WHERE e.status='IN_SCOPE'
      AND e.kind IN ('FALLTHROUGH','BRANCH','CBRANCH','TABLE_CANDIDATE','ASSUMED_CALL_RETURN')
)
SELECT root,pc,reg,width,NOT bool_or(dirty) AS preserved
FROM reach GROUP BY ALL ORDER BY root,pc,reg,width
"""


def preservation(db):
    """All modeled intra-scope paths preserve entry register; not a runtime proof."""
    return db.execute(PRESERVATION_SQL).fetchall()


def collect(db):
    """Read typed operations from raw_ops + graph tables; return forms and kill set."""
    ops = defaultdict(list)
    for pc, idx, opcode, output, inputs in db.execute(TYPED_OPS + " ORDER BY pc,op_index").fetchall():
        validate_node(output)
        for node in inputs:
            validate_node(node)
        ops[pc].append((idx, opcode, output, inputs))
    refs = {}
    for pc, idx, kind, space, target, width in db.execute(
        "SELECT pc,op_index,kind,target_space,target,access_bytes FROM graph_memory"
    ).fetchall():
        if (pc, idx) in refs:
            raise ValueError("duplicate memory reference")
        refs[pc, idx] = (kind, space, target, width)
    forms = []
    for pc, instructions in sorted(ops.items()):
        for idx, expr in local_forms(instructions).items():
            kind, space, target, width = refs.pop((pc, idx))
            if target is not None:
                addr = instructions[[i for i, *_ in instructions].index(idx)][3][1]
                expr = constant(target, addr["size"])
            status = "UNKNOWN" if expr is None else "ABSOLUTE" if expr[0] is None else "ENTRY_REGISTER"
            forms.append((pc, idx, kind, space, width, status, *(expr or (None, None, None, None))))
    if refs:
        raise ValueError("unmatched graph memory rows")
    regs = sorted({(base, width) for _, _, _, _, _, status, base, width, _, _ in forms
                   if status == "ENTRY_REGISTER"})
    kills = set()
    for pc, instructions in ops.items():
        opaque = any(op == "CALLOTHER" for _, op, _, _ in instructions)
        writes = [key(out) for _, _, out, _ in instructions if key(out) is not None]
        for reg, width in regs:
            if opaque or any(overlaps(("register", reg, width), out) for out in writes):
                kills.add((pc, reg, width))
    return forms, regs, sorted(kills)


COMPONENT_SQL = """
WITH RECURSIVE closure(src,dst) AS (
    SELECT pc,pc FROM graph_nodes
    UNION
    SELECT r.src,e.dst FROM closure r JOIN edges e ON e.src=r.dst
    WHERE e.status='IN_SCOPE'
      AND e.kind IN ('FALLTHROUGH','BRANCH','CBRANCH','TABLE_CANDIDATE','ASSUMED_CALL_RETURN')
)
SELECT a.src,min(a.dst) AS component FROM closure a
JOIN closure b ON a.src=b.dst AND a.dst=b.src
GROUP BY a.src ORDER BY a.src
"""


def components(db):
    """SCC labels on the modeled intra-scope graph; no direct call edges."""
    return db.execute(COMPONENT_SQL).fetchall()


TABLES = (
    "typed_pcode", "address_forms", "dataflow_registers", "dataflow_kills",
    "entry_preservation", "dataflow_components",
)


def rows_digest(db, table):
    """Stable digest of ordered typed rows, not physical file bytes."""
    rows = db.execute(f"SELECT * FROM {table} ORDER BY ALL").fetchall()
    return len(rows), hashlib.sha256(
        json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def materialize(db):
    """Build derived data in a new DB with caller-provided read-only source views."""
    raw = json.loads(db.execute("SELECT metadata FROM raw_manifest").fetchone()[0])
    graph = json.loads(db.execute("SELECT metadata FROM graph_manifest").fetchone()[0])
    if (graph["source_logical_sha256"] != raw["logical_sha256"]
            or graph["firmware_sha256"] != raw["firmware_sha256"]):
        raise ValueError("source graph and firmware manifest mismatch")
    forms, regs, kills = collect(db)
    db.execute("BEGIN")
    try:
        db.execute("CREATE TABLE typed_pcode AS " + TYPED_OPS)
        db.execute("""CREATE TABLE address_forms(
            pc UBIGINT,op_index INTEGER,kind VARCHAR,target_space VARCHAR,access_bytes INTEGER,
            status VARCHAR,base_reg UBIGINT,base_width INTEGER,displacement UBIGINT,address_width INTEGER
        )""")
        db.execute("CREATE TABLE dataflow_registers(reg UBIGINT,width INTEGER)")
        db.execute("CREATE TABLE dataflow_kills(pc UBIGINT,reg UBIGINT,width INTEGER)")
        for name, rows in (("address_forms", forms), ("dataflow_registers", regs), ("dataflow_kills", kills)):
            if rows:
                db.executemany(f"INSERT INTO {name} VALUES ({','.join('?' for _ in rows[0])})", rows)
        db.execute("CREATE TEMP VIEW registers AS SELECT * FROM dataflow_registers")
        db.execute("CREATE TEMP VIEW kills AS SELECT * FROM dataflow_kills")
        db.execute("CREATE TABLE entry_preservation AS " + PRESERVATION_SQL)
        db.execute("CREATE TABLE dataflow_components AS " + COMPONENT_SQL)
        db.execute("""CREATE VIEW same_entry_address AS
            WITH anchored AS (
                SELECT p.root,f.* FROM address_forms f JOIN entry_preservation p
                ON f.pc=p.pc AND f.base_reg=p.reg AND f.base_width=p.width
                WHERE p.preserved AND f.status='ENTRY_REGISTER'
            )
            SELECT w.root,w.base_reg,w.base_width,w.displacement,w.address_width,w.target_space,
                   w.pc AS writer,w.op_index AS writer_op,w.access_bytes AS writer_bytes,
                   r.pc AS reader,r.op_index AS reader_op,r.access_bytes AS reader_bytes
            FROM anchored w JOIN anchored r ON w.root=r.root AND w.base_reg=r.base_reg
                AND w.base_width=r.base_width AND w.displacement=r.displacement
                AND w.address_width=r.address_width AND w.target_space=r.target_space
            WHERE w.kind='WRITE' AND r.kind='READ'""")
        counts, hashes = {}, {}
        for table in TABLES:
            counts[table], hashes[table] = rows_digest(db, table)
        receipt = {
            "coverage": "instruction_local_affine_and_modeled_entry_preservation_not_runtime_proof",
            "source_raw_sha256": raw["logical_sha256"],
            "source_graph_sha256": graph["logical_sha256"],
            "firmware_sha256": raw["firmware_sha256"],
            "analyzer_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "counts": counts, "table_sha256": hashes,
        }
        receipt["logical_sha256"] = hashlib.sha256(
            json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        db.execute("CREATE TABLE dataflow_manifest AS SELECT ?::JSON AS metadata", [json.dumps(receipt)])
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return receipt
