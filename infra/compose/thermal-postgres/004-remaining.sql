BEGIN;
SET LOCAL lock_timeout='5s';
CREATE TABLE IF NOT EXISTS telemetry.imports(sha text PRIMARY KEY,source text,bytes bigint,n bigint);
CREATE TABLE IF NOT EXISTS telemetry.etl_archive(LIKE telemetry.imports INCLUDING ALL);
CREATE TABLE IF NOT EXISTS telemetry.events(
 sha text,ordinal bigint,timestamp_ns bigint,provider_id text,provider_name text,event_id integer,
 version integer,task integer,opcode integer,level integer,event jsonb,PRIMARY KEY(sha,ordinal)
);
CREATE INDEX IF NOT EXISTS events_timestamp ON telemetry.events(timestamp_ns);
CREATE TABLE IF NOT EXISTS telemetry.capture_batches(
 sha text PRIMARY KEY,started_ns bigint,ended_ns bigint,events_lost bigint,buffers_lost bigint,mode text
);
CREATE TABLE IF NOT EXISTS telemetry.trace_anchors(
 sha text PRIMARY KEY,tick_start bigint,tick_end bigint,offset_ns bigint,drift_ns bigint
);
CREATE TABLE IF NOT EXISTS telemetry.windows_events(
 event_key text PRIMARY KEY,channel text,record_id bigint,provider text,event_id integer,timestamp_ns bigint,xml text
);
CREATE TABLE IF NOT EXISTS telemetry.windows_batches(
 channel text,query_ns bigint,lookback_ms bigint,n bigint,capped boolean,PRIMARY KEY(channel,query_ns)
);
CREATE TABLE IF NOT EXISTS telemetry.acoustic_captures(
 schema_version integer,first_utc_ns bigint,sha256 text,sample_rate integer,sample_count integer,
 gap_ns bigint,band_edges_hz integer[],stable_peaks jsonb,source_bytes integer,source_mtime_ns bigint,
 PRIMARY KEY(schema_version,first_utc_ns)
);
CREATE TABLE IF NOT EXISTS telemetry.acoustic_seconds(
 schema_version integer,first_utc_ns bigint,second integer,timestamp_ns bigint,
 levels_dbfs double precision[],tones jsonb,PRIMARY KEY(schema_version,first_utc_ns,second),
 FOREIGN KEY(schema_version,first_utc_ns) REFERENCES telemetry.acoustic_captures(schema_version,first_utc_ns)
);
CREATE INDEX IF NOT EXISTS acoustic_seconds_time ON telemetry.acoustic_seconds(timestamp_ns);
GRANT SELECT,INSERT ON telemetry.imports,telemetry.etl_archive,telemetry.events,telemetry.capture_batches,
 telemetry.trace_anchors,telemetry.windows_events,telemetry.windows_batches,telemetry.acoustic_captures,telemetry.acoustic_seconds TO telemetry_ingest;
GRANT SELECT ON ALL TABLES IN SCHEMA telemetry TO telemetry_reader;
COMMIT;
