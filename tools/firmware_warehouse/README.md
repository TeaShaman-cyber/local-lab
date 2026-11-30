# Firmware semantic warehouse — #359

Local, offline, rebuildable candidate index for a caller-provided CR16C binary.
No firmware, output database, Parquet, or original-instruction dump belongs in
Git. Do not upload derived dumps to hosted graph services without separate
authorization. Rollback: discard the generated directory and revert the exporter.

## Build and verify

Use an isolated Python environment and the pinned requirements. Supply the
known SHA-256 of your input. Run from a trusted private working directory
containing the input file; output must be a single new directory name.
The manifest is written last. No recursive deletion of user-supplied paths.

```sh
REPO=/absolute/path/to/local-lab
python -m pip install --require-hashes --only-binary=:all: -r "$REPO/tools/firmware_warehouse/requirements.txt"
python "$REPO/tools/firmware_warehouse/firmware_export.py" INPUT NEW_OUTPUT --sha256 EXPECTED_SHA256
python -m pytest "$REPO/tools/firmware_warehouse" -q
```

The manifest pins source SHA, exporter SHA, SLEIGH spec SHA, versions,
coverage policy, ordered canonical JSONL table digests and row counts. The
database and Parquet are projections of those rows; physical file bytes need
not be stable. Each Parquet table is checked using multiset equality in both
directions. The database, Parquet and manifest are private outputs, not source.

## Query

```sql
-- Explicit numeric address conversion; SQL 0xNN is not a literal.
SELECT pc,kind,target,access_bytes FROM edges
WHERE target_space='ram' AND target=CAST('0x1000' AS UBIGINT)
ORDER BY pc,op_index;

-- Shared address ranges: candidate writers and readers, not proven dataflow.
SELECT * FROM shared_memory WHERE overlap_start=4096 ORDER BY writer,reader;

-- A bounded direct-call plus physical-adjacency walk, not proven execution.
WITH RECURSIVE reach(pc,depth) AS (
  SELECT 0::UBIGINT,0
  UNION
  SELECT s.dst,depth+1 FROM reach r JOIN candidate_steps s ON r.pc=s.src
  WHERE depth<6 AND s.kind IN ('CALL','NEXT_CANDIDATE')
)
SELECT * FROM reach ORDER BY depth,pc;
```

Address domain is raw byte offsets for instructions and direct code targets,
and P-code address space plus offset for memory accesses. Dynamic targets
remain NULL, not zero. P-code relative branches are preserved as operations,
not emitted as machine control-flow edges. Unique varnodes are scoped to
their instruction; space IDs and userop IDs become symbolic names.

All even candidate starts are scanned, including overlapping starts/data;
DECODED is not a proof of code or reachability. Candidate adjacency is
deliberately separate from inferred executable fallthrough. Direct references
do not establish ownership, execution order, or aliasing of dynamic addresses.
A memory edge stores the access width; overlap is a possible dependency,
not a def-use proof. External targets and unresolved transfers are retained.
The exporter fails on unexpected structural inconsistencies. P-code semantics
are a decoder-derived representation, not an independent hardware oracle.
Lean, graph engines and decompilation are optional downstream consumers.
