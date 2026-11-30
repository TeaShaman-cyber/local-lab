"""Bounded constant propagation on the seeded little-endian CR16C P-code graph."""
import hashlib
import json
from collections import defaultdict, deque
from pathlib import Path

from dataflow import rows_digest

BRANCHES = {"BRANCH", "CBRANCH", "BRANCHIND", "RETURN"}
CALLS = {"CALL", "CALLIND"}
# CR16C SLEIGH register-byte locations; raw code addresses are not runtime RA/PC.
CONTROL_REGISTERS = ((32, 4), (50, 4))
FLOW = {"FALLTHROUGH", "BRANCH", "CBRANCH", "TABLE_CANDIDATE", "ASSUMED_CALL_RETURN", "CALL"}


def signed(value, width):
    bits = 8 * width
    return value - (1 << bits) if value >= 1 << (bits - 1) else value


def evaluate(code, output, inputs, args):
    """Narrow bitvector subset. Unknown or unsupported values are not guessed."""
    if output is None or any(a is None for a in args):
        return None
    size = output["size"]
    if not 1 <= size <= 8:
        return None
    bits = 8 * size
    if len(args) == 1:
        a = args[0]
        if code == "INT_SEXT":
            return signed(a, inputs[0]["size"]) % (1 << bits)
        if code in ("COPY", "INT_ZEXT"):
            return a % (1 << bits)
        if code == "INT_NEGATE":
            return ~a % (1 << bits)
        if code == "INT_2COMP":
            return -a % (1 << bits)
        return None
    if len(args) != 2:
        return None
    a, b = args
    if code == "INT_ADD":
        value = a + b
    elif code == "INT_SUB":
        value = a - b
    elif code == "INT_MULT":
        value = a * b
    elif code == "INT_AND":
        value = a & b
    elif code == "INT_OR":
        value = a | b
    elif code == "INT_LEFT":
        value = 0 if b >= bits else a << b
    elif code == "INT_RIGHT":
        value = a >> min(b, 8 * inputs[0]["size"])
    elif code == "INT_SRIGHT":
        value = signed(a, inputs[0]["size"]) >> min(b, 8 * inputs[0]["size"])
    elif code == "SUBPIECE":
        value = a >> min(8 * b, 8 * inputs[0]["size"])
    elif code == "PIECE":
        value = (a << (8 * inputs[1]["size"])) | b
    else:
        return None
    return value % (1 << bits)


def read_bytes(storage, offset, width):
    if not all(offset + i in storage for i in range(width)):
        return None
    return sum(storage[offset + i] << (8 * i) for i in range(width))


def write_bytes(storage, offset, width, value):
    for i in range(width):
        if value is None:
            storage.pop(offset + i, None)
        else:
            storage[offset + i] = (value >> (8 * i)) & 255


def execute(ops, entry):
    """Return post-instruction known register bytes and known LOAD/STORE addresses."""
    registers, unique = dict(entry), {}
    spaces = {"register": registers, "unique": unique}
    addresses = {i: None for i, (code, _, _) in enumerate(ops) if code in ("LOAD", "STORE")}

    # Opaque user ops may change even registers not explicitly named.
    if any(code == "CALLOTHER" for code, _, _ in ops):
        return {}, addresses
    # Conditional/local control can skip writes. Do not execute it linearly.
    if any(code in BRANCHES or (code in CALLS and i != len(ops) - 1)
           for i, (code, _, _) in enumerate(ops)):
        for _, output, _ in ops:
            if output is not None and output["space"] == "register":
                write_bytes(registers, output["offset"], output["size"], None)
        return registers, addresses

    def read(node):
        width = node["size"]
        if not 1 <= width <= 8:
            return None
        if node["space"] == "const":
            return node["offset"] % (1 << (8 * width))
        if node["space"] in spaces:
            return read_bytes(spaces[node["space"]], node["offset"], width)
        return None

    for i, (code, output, inputs) in enumerate(ops):
        if code in ("LOAD", "STORE"):
            addresses[i] = read(inputs[1])
        if output is not None and output["space"] in spaces:
            value = evaluate(code, output, inputs, [read(n) for n in inputs])
            write_bytes(spaces[output["space"]], output["offset"], output["size"], value)
    return registers, addresses


def meet(left, right):
    """At a reachable join keep only equal known bytes; empty means unknown."""
    return {i: v for i, v in left.items() if right.get(i) == v}


def propagate(ops, edges, tables, root, entry, *, max_depth):
    """Bounded call-string contexts; no return summaries or memory values."""
    if not 0 <= max_depth <= 8 or root not in ops:
        raise ValueError("invalid root or call-depth bound")
    adjacency = defaultdict(set)
    for src, dst, kind in edges:
        if src not in ops or dst not in ops or kind not in FLOW:
            raise ValueError("invalid modeled edge")
        adjacency[src].add((dst, kind))
    for src, slots in tables.items():
        if src not in ops or not ops[src] or ops[src][-1][0] != "CALLIND":
            raise ValueError("context table must belong to terminal CALLIND")
        for context, slot, dst in slots:
            if dst not in ops or not context or ":" in context or slot < 0:
                raise ValueError("invalid context target or slot")
            adjacency[src].add((dst, f"CONTEXT:{context}:{slot}"))

    states = {((), root): dict(entry)}
    queue = deque(states)
    pending = set(states)
    stops = set()
    while queue:
        item = queue.popleft()
        pending.remove(item)
        context, pc = item
        after, _ = execute(ops[pc], states[item])
        for dst, kind in sorted(adjacency[pc]):
            next_context, value = context, after
            if kind == "CALL" or kind.startswith("CONTEXT:"):
                if len(context) >= max_depth:
                    stops.add((context, pc, dst, kind))
                    continue
                tag = f"{pc}:{dst}" if kind == "CALL" else f"{pc}:{kind[8:]}:{dst}"
                next_context = (*context, tag)
                value = dict(after)
                for offset, width in CONTROL_REGISTERS:
                    write_bytes(value, offset, width, None)
            if kind == "ASSUMED_CALL_RETURN":
                value = {}
            successor = (next_context, dst)
            joined = value if successor not in states else meet(states[successor], value)
            if successor not in states or joined != states[successor]:
                states[successor] = dict(joined)
                if successor not in pending:
                    queue.append(successor)
                    pending.add(successor)
    return states, stops


def seed_bytes(seeds):
    result = {}
    for offset, width, value in seeds:
        if not (0 <= offset and 1 <= width <= 8 and 0 <= value < 1 << (8 * width)):
            raise ValueError("invalid register seed")
        if any(offset + i in result for i in range(width)):
            raise ValueError("overlapping register seed")
        write_bytes(result, offset, width, value)
    return result


TABLES = {
    "transfer_scenarios": "scenario VARCHAR, root UBIGINT, entry MAP(UBIGINT, UTINYINT), evidence VARCHAR",
    "transfer_states": "scenario VARCHAR, context VARCHAR[], pc UBIGINT, known_bytes MAP(UBIGINT, UTINYINT)",
    "transfer_memory": """scenario VARCHAR, context VARCHAR[], pc UBIGINT, op_index INTEGER,
        kind VARCHAR, target_space VARCHAR, access_bytes INTEGER, address UBIGINT""",
    "transfer_boundaries": "scenario VARCHAR, context VARCHAR[], pc UBIGINT, dst UBIGINT, kind VARCHAR, status VARCHAR",
}


def source_model(db):
    ops = {pc: [] for pc, in db.execute("SELECT pc FROM graph_nodes").fetchall()}
    for pc, idx, code, output, inputs in db.execute(
        "SELECT pc,op_index,opcode,output,inputs FROM typed_pcode ORDER BY pc,op_index"
    ).fetchall():
        if pc not in ops or idx != len(ops[pc]):
            raise ValueError("P-code outside graph or noncontiguous operations")
        ops[pc].append((code, output, inputs))
    if any(not items for items in ops.values()):
        raise ValueError("missing P-code in graph")
    edges = db.execute("SELECT src,dst,kind FROM graph_edges WHERE status='IN_SCOPE'").fetchall()
    tables = defaultdict(list)
    for src, ctx, slot, dst in db.execute(
        "SELECT src,context,slot,dst FROM graph_context_calls WHERE dst IS NOT NULL"
    ).fetchall():
        tables[src].append((ctx, slot, dst))
    memory = {}
    for pc, idx, kind, space, literal, width in db.execute(
        "SELECT pc,op_index,kind,target_space,target,access_bytes FROM graph_memory"
    ).fetchall():
        if (pc, idx) in memory:
            raise ValueError("duplicate memory reference")
        memory[pc, idx] = (kind, space, literal, width)
    boundaries = defaultdict(set)
    for pc, dst, kind, status in db.execute(
        "SELECT src,dst,kind,status FROM graph_edges WHERE status<>'IN_SCOPE'"
    ).fetchall():
        boundaries[pc].add((dst, kind, status))
    return ops, edges, tables, memory, boundaries


def scenario_rows(model, scenario, max_depth):
    ops, edges, tables, memory, boundaries = model
    name, root, evidence = (scenario[k] for k in ("name", "root", "evidence"))
    if not name or not evidence:
        raise ValueError("missing scenario identity or evidence")
    entry = seed_bytes(scenario["entry"])
    states, stops = propagate(ops, edges, tables, root, entry, max_depth=max_depth)
    rows = {name: [] for name in TABLES}
    rows["transfer_scenarios"].append((name, root, dict(sorted(entry.items())), evidence))
    for (context, pc), state in sorted(states.items()):
        prefix = (name, list(context), pc)
        rows["transfer_states"].append((*prefix, dict(sorted(state.items()))))
        for idx, addr in execute(ops[pc], state)[1].items():
            kind, space, literal, width = memory[pc, idx]
            if addr is not None and literal is not None and addr != literal:
                raise ValueError("constant propagation disagrees with literal reference")
            rows["transfer_memory"].append((*prefix, idx, kind, space, width, addr))
        rows["transfer_boundaries"].extend((*prefix, dst, kind, status)
                                           for dst, kind, status in boundaries[pc])
    rows["transfer_boundaries"].extend((name, list(ctx), pc, dst, kind, "DEPTH_LIMIT")
                                       for ctx, pc, dst, kind in stops)
    return rows


def materialize(db, scenarios, *, max_depth):
    """Populate a fresh destination with read-only, matching source views."""
    graph = json.loads(db.execute("SELECT metadata FROM graph_manifest").fetchone()[0])
    dataflow = json.loads(db.execute("SELECT metadata FROM dataflow_manifest").fetchone()[0])
    if (dataflow["source_graph_sha256"] != graph["logical_sha256"]
            or dataflow["source_raw_sha256"] != graph["source_logical_sha256"]
            or dataflow["firmware_sha256"] != graph["firmware_sha256"]):
        raise ValueError("source graph and dataflow manifest mismatch")
    if not scenarios or len({s["name"] for s in scenarios}) != len(scenarios):
        raise ValueError("missing or duplicate scenarios")
    model = source_model(db)
    rows = {name: [] for name in TABLES}
    for scenario in sorted(scenarios, key=lambda s: s["name"]):
        for name, items in scenario_rows(model, scenario, max_depth).items():
            rows[name].extend(items)
    db.execute("BEGIN")
    try:
        for name, schema in TABLES.items():
            db.execute(f"CREATE TABLE {name} ({schema})")
            if rows[name]:
                placeholders = ",".join("?" for _ in rows[name][0])
                db.executemany(f"INSERT INTO {name} VALUES ({placeholders})", rows[name])
        counts, hashes = {}, {}
        for name in TABLES:
            counts[name], hashes[name] = rows_digest(db, name)
            if counts[name] != len(rows[name]):
                raise RuntimeError("transfer row count mismatch")
        receipt = {
            "coverage": "bounded_seeded_static_context_candidates_not_runtime_proof",
            "source_graph_sha256": graph["logical_sha256"],
            "source_dataflow_sha256": dataflow["logical_sha256"],
            "firmware_sha256": graph["firmware_sha256"],
            "analyzer_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "max_depth": max_depth, "counts": counts, "table_sha256": hashes,
        }
        receipt["logical_sha256"] = hashlib.sha256(
            json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        db.execute("CREATE TABLE transfer_manifest AS SELECT ?::JSON AS metadata", [json.dumps(receipt)])
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return receipt
