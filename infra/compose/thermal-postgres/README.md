# Local thermal PostgreSQL pilot (#373)

Operational mirror, not yet canonical. Original collectors, DuckDB, SQLite, and
raw evidence remain untouched. Local cached PostgreSQL 16 image pinned by digest,
no published port, private internal network, persistent named volume, 512 MiB/1
CPU limit. Local Unix-socket trust is confined to the database container (Docker
operators already control that container); TCP authentication is SCRAM. Import
role has SELECT/INSERT only; analytics role SELECT and default read-only.
Generate two independent random passwords locally in a private directory outside
Git (admin_password and reader_password). Set THERMAL_PG_SECRET_ROOT to its
absolute path. Never print secret values. Compose up only after inspecting that
the service/volume names are unused. No cloud route.

From the existing Windows warehouse Python environment run
`python tools/thinkpad_fan/thermal_pg.py --hours 24` once. It reads committed
SQLite rows and a pinned, hash/count-checked Parquet generation, never the active
DuckDB. Each bounded transaction preserves original keys and rejects conflicting
replays. Polls lacking wall timestamps are excluded; energy is the original
package telemetry, not inferred heat. Per-table batches can commit separately;
a failed run is not an all-source atomic snapshot. Source time freshness is not
established by ingestion time. No automatic import or retention yet. Monitor
volume growth before expanding the pilot.

DuckDB reads with the official postgres extension and the telemetry_reader role,
on the dedicated internal Docker network only. Load the extension from a
separate cache with no database credentials; keep secrets out of logs. The
read-only connection is for analysis, not ingestion or schema management.
If the extension cannot be loaded, report the direct route unavailable.
Stop with Compose stop; do not delete the volume or primary evidence.

## Optional post-commit mirror stage

`hardware_warehouse.py --mirror-thermal` stages the latest one-hour overlap
from its existing connection after checkpoint. The connection is closed before
any Docker/PostgreSQL transfer. No full-history Parquet export in this path.
Each source is independently replayed using the existing immutable-key checks.
The mirror subprocess calls share a 45-second admission deadline; each command
has at most the remaining timeout. This is not a hard bound on the entire
warehouse run, serialization, or an already-started server transaction.
A timed-out/failed batch may have committed; replay is safe, not a rollback claim.
`thermal-mirror-last.json` records per-source result, input row count, maximum
source timestamp and age. FRESH means collection time only, not qualified sensor
identity or completeness. Thresholds: ESIF 120s, other sources 900s (provisional).
Empty, failed, stale and future sources degrade the mirror receipt without
invalidating already committed primary data. If a failure exceeds the overlap,
use the explicit bounded historical replay and check coverage; this is not a
lossless replication watermark. Receipt absence/staleness is not success.
Enable only after measuring the current capture/import cycle headroom. The
existing scheduler action is unchanged; do not extend execution limits merely
to hide an overloaded importer. Docker control remains an administrative
boundary; SQL roles do not isolate a user with full Docker daemon control.
The direct scanner attachment remains unverified; refusal cause UNKNOWN.

L14 ETL import budget (#373): retain the admission check before capture and
before opening the warehouse, plus the later import-phase guard. Historical
segments still undergo SHA-256 identity checks (CPU conflicts still rejected).
Only new ETL/CPU transactions invoke the per-write disk budget check; an
unavailable budget probe aborts rather than being classified as a malformed
sidecar. `ETL_IMPORT_TIMING` logs completed-segment count, budget scan count,
scan duration and total stage duration. This optimization does not guarantee
five-minute cadence or eliminate all historical rereads; measure the deployed
cycle before enabling the mirror. Other device-specific import loops unchanged.

For a new warehouse task, the versioned installer accepts `--source` pointing
to the existing absolute directory of the reviewed release (containing
`hardware_warehouse.py`), with optional `--mirror-thermal`. Default configuration
is unchanged; existing tasks are not replaced. Select and verify the source
revision independently before registration. The opt-in is not evidence that the
mirror has completed. Existing-task updates retain the original XML for rollback
and require readback of action, principal, triggers and settings.

## Target: PostgreSQL only for operational SQL writes

The operator selected direct source-to-PostgreSQL ingestion, not a permanent
DuckDB-to-PostgreSQL mirror. `esif_pg.py` reuses the supported WMI collector and
validation, sends original numeric observations directly to `telemetry.esif`,
and never opens SQLite or DuckDB. Raw JSON batches are fsynced before delivery,
renamed from `.pending.json` to `.json` after confirmed delivery, and preserved
for audit/retry. Each replay keeps its original capture key; conflicting data
still fails closed. The finite pilot retains 64 MiB archive admission cap,
16 KiB batch bound, 51s acquisition timeout and 57s shared delivery deadline
relative to run start. These are admission/command bounds, not a hard guarantee
on an already-started server transaction. Pending batches survive delivery
failure; incomplete `.tmp` files are retained for diagnosis, never replayed as
complete. Existing SQLite is historical after cutover, not a second write path.
Switch only the accepted existing ESIF task action to the reviewed release's
`esif_pg.py`; retain the original task XML, expiry, principal and settings.
The old warehouse mirror is transitional and should be disabled once its
replacement source routes are qualified. CPU/poll/ETL/acoustic migration is
still outstanding; preserve original evidence and old reader compatibility
until those sources are migrated. Do not equate the ESIF cutover with complete
warehouse migration.

## Direct CPU/RAPL/MMIO cutover

Apply `002-cpu-full.sql` as database owner once to the existing volume (fresh
Compose initialization includes it). It adds full-fidelity fields to the same
energy/MMIO tables and the immutable CPU batch ledger. No new database or
runtime UPDATE grants. With the old DB-to-DB mirror disabled, run `cpu_pg.py
--enrich-history` once as the local deployment operator: the raw completed
sidecars are decoded using the same validators as the old importer, all
existing projected fields must agree, only absent new fields may be filled,
and samples, MMIO and batch receipt commit together. Historical raw gaps or
conflicting evidence block promotion; preserve files and inspect failures.
Then enable `hardware_warehouse.py --cpu-postgres` in the existing task. It
imports CPU sidecars before opening the legacy database for remaining sources,
never writes CPU rows into DuckDB, and reports failure without falling back to
a second SQL destination. Legacy CPU tables become historical. No parallel
collector. Runtime uses existing SELECT/INSERT role, 10-file transactions,
1 MiB sidecar cap, 1 GiB provisional PG database-size admission cap (not a
hard WAL/volume bound). This flag cannot be combined with `--mirror-thermal`.
Until other sources are migrated, ETL, polls, R17, Smart and acoustic still
use legacy storage. Do not re-enable the old mirror after this schema upgrade.

## Direct TPFan/Smart/R17 source cutover

Apply `003-polls-full.sql` to the existing PostgreSQL volume (fresh Compose
includes it). Reuse original run IDs and validated complete log boundaries;
unknown wall times remain NULL. Each changed run writes new polls, Smart
records, late links and a SHA-256 prefix receipt in one transaction. Committed
prefixes are rechecked on growth; unchanged runs are skipped. A shorter or
changed known prefix fails closed. Smart links are append-only in a separate
relation, with `smart_events` as the compatibility read view; no UPDATE grant.
R17 evidence from the original log and spool is independently committed, even
if no ordinary poll is available. The importer bounds the log at 128 MiB and
a single run transaction at 64 MiB. No new task or intermediate database.
Run `polls_pg.py` for initial catchup from the original source; check all
existing projected poll keys and values. Then enable `--polls-postgres` beside
`--cpu-postgres` in the existing warehouse action. The flag disables legacy
poll/Smart/R17 writes, including on failure. Historical runs absent from the
current source remain in the legacy archive; do not treat current-log replay
as complete historical migration. Do not remove raw logs or legacy archive.

## Complete direct L14 profile

`hardware_warehouse.py --postgres` writes CPU, polls/Smart/R17, new ETL,
EventLog and optional numeric acoustic summaries directly to PostgreSQL. It
never opens the legacy DuckDB writer. The old partial flags remain for older
releases, not a second destination. `004-remaining.sql` initializes the
remaining schema in the same PG volume; existing volume needs one application.
Before switching the existing task, run `remaining_pg.py --catalog-legacy`
from a natural idle window. This one-time read-only catalog records committed
old ETL identities in `etl_archive` (not `imports`), leaving three most recent
captures for direct replay and comparison. Historical events stay in the
original archive and raw ETL; no perpetual migration, deletion or completeness
claim. Run `remaining_pg.py` for initial catchup. ETL loss/anchors and full
JSON event content commit with import receipt, bounded 32 MiB raw, 200000
records and 64 MiB SQL per transaction. PostgreSQL admission: existing 1 GiB
DB size and provisional 512 MiB ETL relation limit checked before writes;
not a hard WAL/disk quota. On cap, raw capture remains and ETL import reports
failure; other source imports are still attempted. Long-term retention must
be decided with measured growth, not automatic deletion. EventLog reuses the
existing provider/channel filter, query cap and noncapped watermark. Acoustic
reuses existing validation/enable flag, 512-file admission and commits 64-file
groups. Preserve raw summary files; old source files absent from disk remain
in the archive. New PostgreSQL rows are not mixed with unqualified historical
values. Existing L14 ACPI aggregate exporter supports `l14 --limit 3 --postgres`:
one read-only PostgreSQL statement projects bounded relevant properties, then
the existing DuckDB aggregate runs in memory; no persistent analytical DB.
Keep the existing least-privilege task settings, verify its access without
changing permissions. Other device profiles unchanged. Full-direct task and
spool XML can be reproduced with the explicit PostgreSQL flag.

### Compact ETL projection (supersedes full-event continuous import)

Apply `005-etl-projection.sql` to the existing volume. New trace transactions
retain original SHA, file path/size, full decoded event count (`imports.n`),
loss metadata and qualified anchors; they store the version-1 ACPI summary in
`acpi_reports` rather than duplicating every decoded event in PostgreSQL.
The existing bounded DuckDB aggregation runs only in memory. An import with
an `acpi_reports` receipt is summary-only: `events` is not a complete trace
history. Previously committed full events and old archive remain unchanged.
For event-level investigations reopen the original ETL, verify its SHA, and
use the existing bounded decoder on demand. No automatic deletion or new
persistent database. The ACPI reader uses a single PostgreSQL snapshot and
combines stored summaries with the existing analytical projection of older
full events. Its output format and qualification rules remain unchanged.
Global database admission and raw storage reserve still apply; the old
full-event relation limit no longer blocks summary-only ingestion.

### Unified on-demand thermal analysis

`thermal_analysis.py --hours 1` reads a bounded UTC interval (1–24 hours)
from PostgreSQL in one statement and from the legacy DuckDB read-only.
`open_analysis(root, start_ns, end_ns)` exposes in-memory `polls`, `energy`,
`mmio`, `esif` and the existing `poll_tach_quality` view to SQL callers.
Original keys are retained; identical overlap is deduplicated and labelled
`origin=both`, otherwise `legacy` or `postgres`. Contradictory overlap fails
closed. Full CPU JSON fields and unsigned words are preserved. MMIO without
its own timestamp uses its parent energy sample time for window selection;
its original NULL timestamp remains NULL. Unknown-time polls are excluded
from this time-window reader, not deleted or imputed. ESIF history is already
in PostgreSQL. Read bounds: 120000 rows per source/table, 64 MiB PostgreSQL
response and temporary materialization per table. Temporary JSONL is removed
before yielding the in-memory connection; no new persistent database. Source
snapshots are separate, not a simultaneous sensor observation. Historical
ETL/EventLog/acoustic detail is outside this initial four-stream reader.

### Lossless ETL archive representation

Both ETL readers resolve `hardware.etl` or `hardware.etl.gz` in a completed
segment. The identity and `imports.bytes` remain those of the original ETL;
conflicting representations, corruption and oversized decompression fail closed.
The decoder materializes compressed evidence into a temporary directory only
while reading it. For new releases use the same logical source path even if the
physical representation is compressed. Do not use an older raw-only reader
on a converted archive; restore the verified original representation first.
`etl_archive.py --limit 12` selects only completed local ETL with matching
committed PostgreSQL/legacy-catalog SHA and size receipts and publishes a
verified gzip representation, retaining originals by default.
`--replace-verified` explicitly opts into replacing the redundant uncompressed
representation after fsync, atomic same-directory rename and verification;
run only in an exclusive maintenance window, with compatible readers deployed.
At most 64 captures per invocation. Incomplete/uncommitted traces are not
eligible. `restore_trace(folder, expected_sha)` reverses the representation
change after verification; no raw information is discarded. Not a backup
against disk failure; no guarantee of directory durability across sudden
power loss. No automatic compression schedule or retention deletion. Current
storage admission/reserve and evidence sidecars remain unchanged.

## E490 native WSL profile (#348)

Use Ubuntu-24.04 WSL2 with native PostgreSQL 16 (no Docker). The dedicated
fresh cluster uses Unix sockets only (listen_addresses = ''), local peer map
from the Windows operator's WSL user to telemetry_ingest and telemetry_reader,
and no password. Apply init.sql with only the reader_password directive removed
and the reader role created without PASSWORD, followed by 002–005 as owner.
Keep the default PostgreSQL admin peer rule, reject both application roles on
other databases. Configure 64 MiB shared buffers, 20 connections, 4 MiB work_mem;
retain pre-change pg_hba/pg_ident/postgresql.conf backups. Verify both roles,
reader transaction_read_only, no TCP listener and schema before import.

Run e490_wsl_warehouse.py --root C:/Theseus/E490 --catalog-legacy once in
an idle window, then --import-only. Existing original poll log, ETL and legacy
DuckDB remain in place. Catalog only committed historic capture identities,
replay latest three and new complete traces into compact ACPI reports.
Incomplete captures are retained and reported degraded but do not block later
complete traces. At most 12 uncommitted complete captures per cycle; remainder
reported pending. Windows EventLog and poll import are independent stages.
Optional --cpu-seconds (0 by default, maximum 180) reuses the L14 CPU reader,
interval collector, sidecar validation and PostgreSQL importer. Stage signed
IntelMSR/IntelMCHBAR 0.2.12 modules with their existing pinned digests under
C:/Theseus/E490/msr-probe-348; do not replace TPFan modules or its driver.
CPU-only batches are kept under warehouse/cpu-msr/etl, published by directory
rename, then replayed via the existing CPU importer. MMIO unavailability is
explicit and does not invalidate successful MSR samples. Separate CPU capture
and import stages preserve pending evidence on failure. Optional --esif reuses the existing five-sample WMI collector and raw batch
replay with the WSL transaction transport. E490 exports seven channels; d7
is SQL NULL, raw zero values preserved, source_time_ms remains NULL. No
physical identity inferred. Optional --acoustic imports only compact local summaries
using the existing marker and importer; no microphone access in the warehouse.
Use the existing acoustic_continuous.py with --root C:/Theseus/E490/warehouse
and an explicit bounded --expires, pinned endpoint, and separate interactive
least-privilege scheduled task. No retained PCM or network transfer. Do not mount active PostgreSQL data files across runtimes.

After exact-source runtime verification, switch only the existing E490 Hardware
Warehouse task action to the reviewed script (--root C:/Theseus/E490 --seconds
30, optional --cpu-seconds 120 for an initial five-minute-cycle pilot), retain
triggers/principal/settings and original XML for rollback. WSL
must be registered to that task's user. Status wsl-warehouse-last.json and
wsl-warehouse-run.log are separate from legacy receipts. Restore original task
action to roll back; never delete the original evidence or PG data. DB admission
1 GiB and Windows raw storage budget/reserve unchanged; these are admission
bounds, not hard disk quotas. This profile does not control the fan.
