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
