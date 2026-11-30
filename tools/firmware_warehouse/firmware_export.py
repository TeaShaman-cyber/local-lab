"""Private, reproducible candidate index of raw CR16C firmware; no live I/O."""
import argparse
import hashlib
import json
import re
import tempfile
from pathlib import Path

import duckdb
import pypcode

LANGUAGE = "CR16C:LE:16:default"
SCHEMA_VERSION = 1
SCHEMAS = {
    "instructions": {
        "pc": "UBIGINT", "status": "VARCHAR", "length": "INTEGER",
        "bytes_hex": "VARCHAR", "mnemonic": "VARCHAR", "body": "VARCHAR",
    },
    "pcode_ops": {
        "pc": "UBIGINT", "op_index": "INTEGER", "opcode": "VARCHAR",
        "output": "JSON", "inputs": "JSON",
    },
    "edges": {
        "pc": "UBIGINT", "op_index": "INTEGER", "kind": "VARCHAR",
        "target_space": "VARCHAR", "target": "UBIGINT", "access_bytes": "INTEGER",
    },
}
ORDERS = {"instructions": "pc", "pcode_ops": "pc,op_index", "edges": "pc,op_index"}


def varnode(node, opcode, index):
    if node is None:
        return None
    if index == 0 and opcode in ("LOAD", "STORE"):
        return {"space": "space_id", "symbol": node.getSpaceFromConst().name, "size": node.size}
    if index == 0 and opcode == "CALLOTHER":
        return {"space": "userop_id", "symbol": node.getUserDefinedOpName(), "size": node.size}
    return {"space": node.space.name, "offset": str(node.offset), "size": node.size}


def edge(opcode, inputs):
    if opcode in ("LOAD", "STORE"):
        addr = inputs[1]
        target = int(addr["offset"]) if addr["space"] == "const" else None
        return ("READ" if opcode == "LOAD" else "WRITE", inputs[0]["symbol"], target)
    if opcode in ("CALL", "BRANCH", "CBRANCH"):
        dest = inputs[0]
        if dest["space"] == "const":  # intra-instruction P-code relative branch
            return None
        if dest["space"] == "ram":
            return (opcode, "raw_code", int(dest["offset"]))
        return (opcode, "unresolved", None)
    if opcode in ("CALLIND", "BRANCHIND", "RETURN"):
        return (opcode, "unresolved", None)
    return None


def decode(firmware):
    ctx = pypcode.Context(LANGUAGE)
    for pc in range(0, len(firmware), 2):
        ins = {"pc": pc, "status": "DECODE_ERROR", "length": None,
               "bytes_hex": None, "mnemonic": None, "body": None}
        ops, edges = [], []
        window = firmware[pc:pc + 6]
        try:
            instructions = ctx.disassemble(window, base_address=pc, offset=0, max_instructions=1).instructions
            if not instructions:
                yield ins, ops, edges
                continue
            d = instructions[0]
            if d.addr.offset != pc or d.length not in (2, 4, 6):
                raise RuntimeError(f"unexpected decoder address/length at {pc:x}")
            if pc + d.length > len(firmware):
                ins["status"] = "TRUNCATED"
                yield ins, ops, edges
                continue
            ins.update(length=d.length, bytes_hex=firmware[pc:pc+d.length].hex(),
                       mnemonic=d.mnem, body=d.body, status="DECODED")
            raw = ctx.translate(window, base_address=pc, offset=0, max_instructions=1).ops
            mark = raw[0]
            if (mark.opcode.name != "IMARK" or len(mark.inputs) != 1
                    or mark.inputs[0].offset != pc or mark.inputs[0].size != d.length):
                raise RuntimeError(f"translation boundary mismatch at {pc:x}")
            for idx, op in enumerate(raw[1:]):
                name = op.opcode.name
                args = [varnode(n, name, i) for i, n in enumerate(op.inputs)]
                ops.append({"pc": pc, "op_index": idx, "opcode": name,
                            "output": varnode(op.output, name, -1), "inputs": args})
                ref = edge(name, args)
                if ref:
                    kind, space, target = ref
                    edges.append({"pc": pc, "op_index": idx, "kind": kind,
                                  "target_space": space, "target": target,
                                  "access_bytes": op.output.size if kind == "READ" else
                                  op.inputs[2].size if kind == "WRITE" else None})
        except (pypcode.BadDataError, pypcode.UnimplError):
            if ins["status"] == "DECODED":
                ins["status"] = "TRANSLATION_ERROR"
            ops, edges = [], []
        yield ins, ops, edges


def extract(firmware, directory):
    counts = dict.fromkeys(SCHEMAS, 0)
    hashes = {name: hashlib.sha256() for name in SCHEMAS}
    from contextlib import ExitStack
    with ExitStack() as stack:
        streams = {n: stack.enter_context((directory / f"{n}.jsonl").open("xb")) for n in SCHEMAS}
        for ins, ops, edges in decode(firmware):
            for name, rows in zip(SCHEMAS, ([ins], ops, edges)):
                for row in rows:
                    line = (json.dumps(row, separators=(",", ":"), sort_keys=True) + "\n").encode()
                    streams[name].write(line)
                    hashes[name].update(line)
                    counts[name] += 1
    return counts, {k: v.hexdigest() for k, v in hashes.items()}


def validate_output_name(name):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", name):
        raise ValueError("output must be a single safe directory name")
    return name


def read_firmware(workspace, name):
    root = Path(workspace).resolve(strict=True)
    relative = Path(name)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("firmware must be inside the workspace")
    source = (root / relative).resolve(strict=True)
    if not source.is_relative_to(root) or not source.is_file():
        raise ValueError("firmware must be a file inside the workspace")
    return source.read_bytes()


def build(firmware, workspace, name):
    workspace = Path(workspace).resolve(strict=True)
    output = workspace / validate_output_name(name)
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    with tempfile.TemporaryDirectory(dir=workspace) as temp:
        stage = Path(temp)
        root = stage / "rows"
        root.mkdir()
        counts, digests = extract(firmware, root)
        metadata = {
            "schema_version": SCHEMA_VERSION, "language": LANGUAGE,
            "exporter_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "sleigh_sha256": hashlib.sha256(Path(pypcode.ArchLanguage.from_id(LANGUAGE).slafile_path).read_bytes()).hexdigest(),
            "pypcode": pypcode.__version__, "duckdb": duckdb.__version__,
            "firmware_sha256": hashlib.sha256(firmware).hexdigest(),
            "firmware_bytes": len(firmware), "address_domain": "raw_byte_offset",
            "coverage": "all_even_candidate_starts_not_reachability",
            "counts": counts, "table_sha256": digests,
        }
        metadata["logical_sha256"] = hashlib.sha256(
            json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        with duckdb.connect(str(stage / "firmware.duckdb")) as db:
            db.execute("SET threads=2; SET memory_limit='768MB'")
            for name, schema in SCHEMAS.items():
                cols = ",".join(f"{key} {typ}" for key, typ in schema.items())
                db.execute(f"CREATE TABLE {name} ({cols})")
                if counts[name]:
                    db.execute(f"INSERT INTO {name} SELECT * FROM read_json(?, columns={schema!r}, format='newline_delimited')",
                               [str(root / f"{name}.jsonl")])
                path = str(stage / f"{name}.parquet")
                db.execute(f"COPY (SELECT * FROM {name} ORDER BY {ORDERS[name]}) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)", [path])
                for left, right in ((name, "read_parquet(?)"), ("read_parquet(?)", name)):
                    diff = db.execute(f"SELECT count(*) FROM (SELECT * FROM {left} EXCEPT ALL SELECT * FROM {right})", [path]).fetchone()[0]
                    if diff:
                        raise RuntimeError(f"Parquet mismatch: {name}")
                if db.execute(f"SELECT count(*) FROM {name}").fetchone()[0] != counts[name]:
                    raise RuntimeError(f"row count mismatch: {name}")
            db.execute("CREATE TABLE manifest AS SELECT ?::JSON AS metadata", [json.dumps(metadata, sort_keys=True)])
            db.execute("""CREATE VIEW dependency_edges AS
                SELECT 'code:' || pc AS src, 'mem:' || target_space || ':' || target AS dst, kind
                FROM edges WHERE kind='WRITE' AND target IS NOT NULL
                UNION ALL
                SELECT 'mem:' || target_space || ':' || target, 'code:' || pc, kind
                FROM edges WHERE kind='READ' AND target IS NOT NULL
                UNION ALL
                SELECT 'code:' || pc, 'code:' || target, kind FROM edges
                WHERE target_space='raw_code' AND target IS NOT NULL""")
            db.execute("""CREATE VIEW candidate_steps AS
                SELECT pc AS src,target AS dst,kind FROM edges
                WHERE target_space='raw_code' AND target IS NOT NULL
                UNION ALL
                SELECT a.pc,b.pc,'NEXT_CANDIDATE' FROM instructions a
                JOIN instructions b ON b.pc=a.pc+a.length
                WHERE a.status='DECODED' AND b.status='DECODED'""")
            db.execute("""CREATE VIEW shared_memory AS
                SELECT w.pc AS writer, r.pc AS reader, w.target_space,
                       greatest(w.target,r.target) AS overlap_start,
                       least(w.target::HUGEINT+w.access_bytes,r.target::HUGEINT+r.access_bytes) AS overlap_end_exclusive
                FROM edges w JOIN edges r ON w.target_space=r.target_space
                AND w.target::HUGEINT < r.target::HUGEINT+r.access_bytes
                AND r.target::HUGEINT < w.target::HUGEINT+w.access_bytes
                WHERE w.kind='WRITE' AND r.kind='READ'""")
        (stage / "manifest.json").write_text(json.dumps(metadata, indent=2, sort_keys=True) + "\n")
        # Reserve a fresh directory without replacing or deleting any existing
        # path. The manifest is the final completion marker.
        output.mkdir(mode=0o700, exist_ok=False)
        for filename in ("firmware.duckdb", *(f"{n}.parquet" for n in SCHEMAS), "manifest.json"):
            (stage / filename).rename(output / filename)
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", help="relative path in current workspace")
    parser.add_argument("output", help="new directory name in current workspace")
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    workspace = Path.cwd().resolve()
    try:
        validate_output_name(args.output)
        data = read_firmware(workspace, args.firmware)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    if hashlib.sha256(data).hexdigest() != args.sha256:
        parser.error("firmware SHA256 mismatch")
    print(json.dumps(build(data, workspace, args.output), sort_keys=True))


if __name__ == "__main__":
    main()
