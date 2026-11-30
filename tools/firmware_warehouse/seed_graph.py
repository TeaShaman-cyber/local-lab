"""Static seed-scoped P-code graph; no runtime reachability claim."""
import hashlib
import json
from collections import deque
from pathlib import Path


def signed_offset(node):
    value = int(node["offset"])
    bits = 8 * node["size"]
    if not 0 <= value < 1 << bits:
        raise ValueError("relative offset exceeds varnode width")
    return value - (1 << bits) if value >= 1 << (bits - 1) else value


def flow(pc, length, ops):
    """Machine edges from all syntactic paths through one P-code instruction."""
    pending = [(0, False)]
    seen = set()
    edges = set()
    while pending:
        index, called = pending.pop()
        if (index, called) in seen:
            continue
        seen.add((index, called))
        if not 0 <= index <= len(ops):
            raise ValueError("P-code branch outside instruction")
        if index == len(ops):
            edges.add((pc + length, "ASSUMED_CALL_RETURN" if called else "FALLTHROUGH"))
            continue
        opcode, operand = ops[index]
        if opcode in ("BRANCH", "CBRANCH"):
            if operand["space"] == "const":
                pending.append((index + signed_offset(operand), called))
            else:
                target = int(operand["offset"]) if operand["space"] == "ram" else None
                edges.add((target, opcode))
            if opcode == "CBRANCH":
                pending.append((index + 1, called))
        elif opcode in ("CALL", "CALLIND"):
            target = int(operand["offset"]) if opcode == "CALL" and operand["space"] == "ram" else None
            edges.add((target, opcode))
            pending.append((index + 1, True))
        elif opcode in ("BRANCHIND", "RETURN"):
            edges.add((None, opcode))
        else:
            pending.append((index + 1, called))
    return edges


def resolve_table(data, offset, count, relocation, valid_starts, *, nullable=False):
    """Decode an evidenced little-endian 32-bit word-pointer table."""
    if offset < 0 or count <= 0 or offset + 4 * count > len(data):
        raise ValueError("table exceeds input")
    rows = []
    for slot in range(count):
        address = offset + slot * 4
        pointer = int.from_bytes(data[address:address + 4], "little")
        if pointer == 0 and nullable:
            rows.append((slot, None))
            continue
        target = 2 * pointer - relocation
        if target not in valid_starts:
            raise ValueError(f"unvalidated target at slot {slot}")
        rows.append((slot, target))
    return rows


def walk(instructions, seeds, ranges, tables):
    """Bounded static closure, retaining out-of-scope and unresolved edges."""
    def inside(pc):
        return any(lo <= pc < hi for lo, hi in ranges)

    queue = deque(sorted(set(seeds)))
    nodes = set()
    edges = set()
    while queue:
        pc = queue.popleft()
        if pc in nodes:
            continue
        if not inside(pc) or pc not in instructions:
            raise ValueError(f"invalid seed or in-scope target: {pc}")
        nodes.add(pc)
        length, ops = instructions[pc]
        outgoing = flow(pc, length, ops)
        candidates = {(target, kind, None) for target, kind in outgoing}
        if pc in tables:
            if (None, "BRANCHIND") not in outgoing:
                raise ValueError("table source is not an indirect branch")
            candidates.update((target, "TABLE_CANDIDATE", slot) for slot, target in tables[pc])
        for target, kind, slot in candidates:
            if target is None:
                status = "UNRESOLVED"
            elif not inside(target):
                status = "OUTSIDE_SCOPE"
            elif target not in instructions:
                status = "MISSING_DECODE"
            else:
                status = "IN_SCOPE"
                queue.append(target)
            edges.add((pc, target, kind, status, slot))
    last_end = -1
    for pc in sorted(nodes):
        if pc < last_end:
            raise ValueError(f"overlapping reachable instruction at {pc}")
        last_end = pc + instructions[pc][0]
    return nodes, edges


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def ordered(rows):
    return sorted(rows, key=lambda row: json.dumps(row, separators=(",", ":")))


def scoped_instructions(source, ranges):
    instructions = {}
    for lo, hi in ranges:
        if not 0 <= lo < hi:
            raise ValueError("invalid scope")
        for pc, length in source.execute(
            "SELECT pc,length FROM instructions WHERE status='DECODED' AND pc>=? AND pc<?",
            [lo, hi],
        ).fetchall():
            if pc + length <= hi:
                instructions[pc] = (length, [])
    seen = set()
    for lo, hi in ranges:
        for pc, idx, opcode, args in source.execute(
            "SELECT pc,op_index,opcode,inputs FROM pcode_ops WHERE pc>=? AND pc<? ORDER BY pc,op_index",
            [lo, hi],
        ).fetchall():
            if pc not in instructions or (pc, idx) in seen:
                continue
            seen.add((pc, idx))
            operands = json.loads(args)
            instructions[pc][1].append((opcode, operands[0] if operands else None))
    return instructions


GRAPH_SCHEMAS = {
    "graph_roots": "pc UBIGINT, evidence VARCHAR",
    "graph_nodes": "pc UBIGINT, length INTEGER",
    "graph_edges": "src UBIGINT, dst UBIGINT, kind VARCHAR, status VARCHAR, slot INTEGER",
    "graph_membership": "root UBIGINT, pc UBIGINT",
    "graph_table_slots": "src UBIGINT, slot INTEGER, dst UBIGINT, file_offset UBIGINT, relocation UBIGINT, evidence VARCHAR",
    "graph_memory": "pc UBIGINT, op_index INTEGER, kind VARCHAR, target_space VARCHAR, target UBIGINT, access_bytes INTEGER",
    "graph_context_calls": "src UBIGINT, context VARCHAR, slot INTEGER, dst UBIGINT, file_offset UBIGINT, relocation UBIGINT, evidence VARCHAR",
}


def graph_records(source, firmware, spec):
    manifest = json.loads(source.execute("SELECT metadata FROM manifest").fetchone()[0])
    if hashlib.sha256(firmware).hexdigest() != manifest["firmware_sha256"]:
        raise ValueError("firmware SHA mismatch")
    if manifest.get("address_domain") != "raw_byte_offset":
        raise ValueError("unexpected address domain")
    ranges = sorted((int(lo), int(hi)) for lo, hi in spec["ranges"])
    if any(b > c for (_, b), (c, _) in zip(ranges, ranges[1:])):
        raise ValueError("overlapping scope ranges")
    if any(hi > len(firmware) for lo, hi in ranges):
        raise ValueError("scope outside firmware")
    roots = [(r["pc"], r["evidence"]) for r in spec["roots"]]
    if not roots or len({pc for pc, _ in roots}) != len(roots):
        raise ValueError("missing or duplicate roots")
    if any(not evidence for _, evidence in roots):
        raise ValueError("missing root evidence")
    instructions = scoped_instructions(source, ranges)
    tables, slots = {}, []
    for t in spec["tables"]:
        pc, offset, count, relocation = (t[k] for k in ("pc", "offset", "count", "relocation"))
        if pc in tables or pc not in instructions or not t["evidence"]:
            raise ValueError("invalid table evidence")
        if (None, "BRANCHIND") not in flow(pc, *instructions[pc]):
            raise ValueError("table source is not an indirect branch")
        tables[pc] = resolve_table(firmware, offset, count, relocation, set(instructions))
        slots.extend((pc, slot, dst, offset + 4 * slot, relocation, t["evidence"])
                     for slot, dst in tables[pc])
    contexts, context_calls = set(), []
    for t in spec.get("call_tables", []):
        pc, offset, count, relocation = (t[k] for k in ("pc", "offset", "count", "relocation"))
        context = t["context"]
        if not context or not t["evidence"] or pc not in instructions or (pc, context) in contexts:
            raise ValueError("invalid contextual table evidence")
        if (None, "CALLIND") not in flow(pc, *instructions[pc]):
            raise ValueError("context table source is not an indirect call")
        contexts.add((pc, context))
        for slot, dst in resolve_table(firmware, offset, count, relocation, set(instructions), nullable=True):
            context_calls.append((pc, context, slot, dst, offset + 4 * slot, relocation, t["evidence"]))
    nodes, edges = walk(instructions, [pc for pc, _ in roots], ranges, tables)
    members = []
    for pc, _ in roots:
        reachable, _ = walk(instructions, [pc], ranges, tables)
        members.extend((pc, n) for n in reachable)
    memory = source.execute(
        """SELECT pc,op_index,kind,target_space,target,access_bytes
        FROM edges WHERE kind IN ('READ','WRITE') AND pc IN (SELECT unnest(?::UBIGINT[]))""",
        [sorted(nodes)],
    ).fetchall()
    rows = {
        "graph_roots": roots,
        "graph_nodes": [(pc, instructions[pc][0]) for pc in nodes],
        "graph_edges": edges,
        "graph_membership": members,
        "graph_table_slots": slots,
        "graph_memory": memory,
        "graph_context_calls": context_calls,
    }
    receipt = {
        "coverage": "seed_scoped_static_candidate_not_runtime_proof",
        "source_logical_sha256": manifest["logical_sha256"],
        "firmware_sha256": manifest["firmware_sha256"],
        "spec_sha256": digest(spec),
        "graph_source_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "counts": {name: len(items) for name, items in rows.items()},
        "table_sha256": {name: digest(ordered(items)) for name, items in rows.items()},
    }
    receipt["logical_sha256"] = digest(receipt)
    return rows, receipt


def materialize(source, target, firmware, spec):
    """Populate an empty destination database, verifying each logical table."""
    rows, receipt = graph_records(source, firmware, spec)
    target.execute("BEGIN")
    try:
        for name, schema in GRAPH_SCHEMAS.items():
            items = ordered(rows[name])
            target.execute(f"CREATE TABLE {name} ({schema})")
            if items:
                placeholders = ",".join("?" for _ in items[0])
                target.executemany(f"INSERT INTO {name} VALUES ({placeholders})", items)
            if digest(ordered(target.execute(f"SELECT * FROM {name}").fetchall())) != receipt["table_sha256"][name]:
                raise RuntimeError(f"graph readback mismatch: {name}")
        target.execute("CREATE TABLE graph_manifest AS SELECT ?::JSON AS metadata", [json.dumps(receipt)])
        target.execute("""CREATE VIEW graph_shared_memory AS
            SELECT w.pc AS writer,r.pc AS reader,w.target_space,
                   greatest(w.target,r.target) AS overlap_start,
                   least(w.target::HUGEINT+w.access_bytes,r.target::HUGEINT+r.access_bytes) AS overlap_end_exclusive
            FROM graph_memory w JOIN graph_memory r ON w.target_space=r.target_space
            AND w.target::HUGEINT<r.target::HUGEINT+r.access_bytes
            AND r.target::HUGEINT<w.target::HUGEINT+w.access_bytes
            WHERE w.kind='WRITE' AND r.kind='READ'""")
        target.execute("COMMIT")
    except BaseException:
        target.execute("ROLLBACK")
        raise
    return receipt
