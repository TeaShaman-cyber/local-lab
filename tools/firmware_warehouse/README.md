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

## Seed-scoped structural graph (#361)

The raw candidate index is unchanged. The optional second stage uses
`seed_graph.materialize(source_connection, empty_destination_connection,
firmware_bytes, spec)` to materialize a separate database. Use a read-only
source connection and a fresh destination in the private workspace. Keep
the firmware and concrete evidence spec private. The manifest binds the
input firmware hash, source index logical hash, graph module hash and spec hash.
All graph tables are read back and checked against canonical logical digests.

The spec contains half-open raw-byte `ranges`, explicit `roots` with
`pc` and an evidence description, and `tables` with indirect branch
`pc`, raw file `offset`, slot `count`, `relocation` and `evidence`.
Each evidenced little-endian 32-bit word pointer resolves as
`2 * pointer - relocation`. The table targets must be decoded in scope;
this is not proof of executable boundaries or guard feasibility.
Optional `call_tables` have the same fields plus a `context` label
(e.g. a stage identifier); null slots remain null and these context
candidates are not automatically traversed as unconditional calls.

`graph_nodes` excludes overlapping starts; the walk rejects an
overlap instead of silently choosing a side. `graph_edges` models local
P-code branch paths, direct transfers, normal fallthrough and explicitly
assumed call returns. Unresolved returns/indirect transfers and outside
scope targets remain visible. Known table candidates supplement rather
than erase the unresolved indirect edge. Roots are evidence-scoped,
not necessarily entry points of independent functions; seed membership
is not dynamic execution, path feasibility or proof of ownership.
The graph does not interpret opaque CALLOTHER semantics.

```sql
SELECT * FROM graph_context_calls ORDER BY src, context, slot;
SELECT * FROM graph_shared_memory WHERE overlap_start=4096;
WITH RECURSIVE reach(pc,depth) AS (
  SELECT 0::UBIGINT,0
  UNION
  SELECT e.dst,depth+1 FROM reach r JOIN graph_edges e ON r.pc=e.src
  WHERE e.status='IN_SCOPE' AND depth<12
)
SELECT pc,min(depth) FROM reach GROUP BY pc ORDER BY min(depth),pc;
```

For portability, export each `GRAPH_SCHEMAS` table with DuckDB
`COPY (SELECT * FROM table_name ORDER BY ALL) TO ... (FORMAT PARQUET,
COMPRESSION ZSTD)`. Check `EXCEPT ALL` in both directions against
`read_parquet` and write the manifest last. Use SQL graph queries
without installing a graph service; context-sensitive data-flow and
whole-firmware reachability remain separate future layers.

## Typed address expressions and structural cycles (#363)

The third stage uses DuckDB 1.5.5 without extensions. Call
`dataflow.materialize(destination_connection)` with these source views
in a fresh private destination:

| View | Read-only source |
| --- | --- |
| raw_ops | raw index pcode_ops |
| raw_manifest | raw index manifest |
| graph_manifest, graph_nodes, graph_memory | seeded graph tables |
| roots, edges | graph_roots, graph_edges |

Use TEMP views over read-only attached databases so the derived output is
portable without external paths. The two source manifests must agree on
the raw index and firmware identity. The result manifest binds both logical
source hashes and the analyzer source hash. The raw P-code remains untouched;
`typed_pcode` projects its operands to native STRUCT and LIST, with explicit
numeric casts and optional symbolic space IDs. Six physical derived tables
are deterministically ordered for logical hashing and can be exported to
Parquet with the same two-way multiset checks as the previous stages.

`address_forms` expresses a local memory operand as a literal or locally
computed constant (ABSOLUTE), an entry-register plus modular displacement
(ENTRY_REGISTER), or UNKNOWN. Only a narrow straight-line P-code subset is
interpreted; partially overwritten varnodes, unsupported operations, and
intra-instruction control/opaque operations are conservative. Displacements
are unsigned modular values; they are not absolute physical addresses unless
the form is ABSOLUTE. This is a CR16C RAM analysis, not a general alias oracle.

`entry_preservation` uses recursive UNION over a two-state domain
(clean/dirty) for each root, instruction and entry-register varnode.
Any overlapping register write or opaque CALLOTHER marks that path dirty;
assumed call returns kill entry-register preservation and direct call edges
are excluded. A merge of clean and dirty is dirty. A cycle can invalidate
an earlier clean arrival. The result only concerns modeled in-scope paths,
not unknown re-entry, interrupt effects, indirect targets, actual register
values or cross-call semantics. The `same_entry_address` view matches reads
and writes with a common root, preserved entry base, exact modular displacement,
address width and space. This is a same-address candidate, not an ordered
def-use edge or evidence that two paths execute in the same invocation.

`dataflow_components` labels strongly connected components of the modeled
graph with the smallest member address (mutual recursive reachability).
The edge policy matches entry preservation except for the kill state;
table candidates and assumed call returns remain structural assumptions.
The all-pairs closure is suitable for the current small scope, not a
whole-firmware scalability claim. A future graph engine can consume the
same edge table without changing source facts.

```sql
SELECT status,count(*) FROM address_forms GROUP BY status;
SELECT * FROM same_entry_address ORDER BY root,base_reg,displacement,writer,reader;
SELECT component,count(*) AS n FROM dataflow_components
GROUP BY component HAVING count(*)>1 ORDER BY n DESC,component;
```

DuckDB resources informing this design:

- [Recursive CTEs with USING KEY (2025)](https://duckdb.org/2025/05/23/using-key)
  — keyed state is useful when updates are needed; duplicate keys in one
  iteration require deterministic aggregation/selection. For monotone
  finite-set closure we use ordinary deduplicating UNION.
- [Native nested types](https://duckdb.org/docs/stable/sql/data_types/struct)
  and [JSON transformation](https://duckdb.org/docs/1.5/data/json/json_functions).
- [Range joins / IEJoin](https://duckdb.org/2022/05/27/iejoin)
  — relevant to byte-range alias candidates, not a substitute for value analysis.
- [petgraph community extension](https://duckdb.org/community_extensions/extensions/petgraph_ext)
  — optional algorithms; no extension installed or required for this stage.

## Bounded context propagation (#365)

The optional fourth stage uses `transfer.materialize(destination, scenarios,
max_depth=3)` with temporary views over read-only source databases:
`graph_manifest`, `graph_nodes`, `graph_edges`, `graph_context_calls`,
`graph_memory` from the seeded graph; `typed_pcode` and
`dataflow_manifest` from the third stage. Source manifest identities
must agree. No firmware or private scenario fixtures are committed.

Each scenario supplies a unique `name`, raw entry `root`, `evidence`
description and `entry` triples [register byte offset, byte width, value].
The triples must not overlap. Values are little-endian CR16C P-code
register bytes, not hardware register numbers. Missing bytes mean
unknown; a join keeps only bytes equal on every arriving modeled path.
Unique temporaries are instruction-local. Unsupported arithmetic, LOAD
values and opaque operations cannot produce guessed constants. Conditional
or internal P-code control invalidates potentially written registers
rather than executing conditional writes linearly.

The worklist walks the existing static edge table. Direct calls and
evidenced indirect table slots get distinct bounded call strings. The
raw-file return/PC register values are discarded on call entry because
they do not necessarily represent relocated runtime code addresses.
On the assumed return edge all register knowledge is dropped; no return
summary or memory-value model is implemented. Contextual indirect slots
remain candidates, not proven selector feasibility. Depth limits and
unresolved/out-of-scope edges are retained in `transfer_boundaries`.
Register constants and resulting addresses are relative to the supplied
scenario and modeled paths, not assertions about live hardware.

```sql
SELECT scenario,pc,kind,address,access_bytes
FROM transfer_memory WHERE address IS NOT NULL ORDER BY ALL;
SELECT scenario,context,pc,known_bytes FROM transfer_states ORDER BY ALL;
SELECT scenario,status,count(*) FROM transfer_boundaries GROUP BY ALL;
```

Known bytes use native DuckDB MAP(UBIGINT, UTINYINT), with context stored
as VARCHAR[]; four physical tables have canonical row digests and can be
exported to Parquet with the same bidirectional EXCEPT ALL readback checks.
The private reproduction driver writes the manifest last. Worklist
evaluation handles the finite abstract register domain; DuckDB remains
the persistent query and evidence surface. No new graph extension,
solver or cloud service is required. This is not a full machine emulator,
a whole-program analysis or an ordered def-use proof.
