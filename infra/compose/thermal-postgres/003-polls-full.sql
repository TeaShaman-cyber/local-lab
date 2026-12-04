BEGIN;
SET LOCAL lock_timeout='5s';
ALTER TABLE telemetry.polls ALTER COLUMN wall_ns DROP NOT NULL;
CREATE TABLE IF NOT EXISTS telemetry.poll_receipts(
 sha text PRIMARY KEY, run_id text NOT NULL, bytes bigint NOT NULL CHECK(bytes>0),
 n bigint NOT NULL CHECK(n>0), last_seq bigint NOT NULL CHECK(last_seq>0)
);
CREATE INDEX IF NOT EXISTS poll_receipts_run_bytes ON telemetry.poll_receipts(run_id,bytes DESC);
CREATE TABLE IF NOT EXISTS telemetry.smart_records(
 run_id text NOT NULL,byte_offset bigint NOT NULL,tick bigint,kind text, payload text,
 parse_status text,line_sha256 text,PRIMARY KEY(run_id,byte_offset)
);
CREATE TABLE IF NOT EXISTS telemetry.smart_links(
 run_id text NOT NULL,byte_offset bigint NOT NULL,seq bigint NOT NULL,
 PRIMARY KEY(run_id,byte_offset),
 FOREIGN KEY(run_id,byte_offset) REFERENCES telemetry.smart_records(run_id,byte_offset),
 FOREIGN KEY(run_id,seq) REFERENCES telemetry.polls(run_id,seq)
);
CREATE OR REPLACE VIEW telemetry.smart_events AS
 SELECT r.run_id,r.byte_offset,r.tick,r.kind,l.seq,r.payload,r.parse_status,r.line_sha256
 FROM telemetry.smart_records r LEFT JOIN telemetry.smart_links l USING(run_id,byte_offset);
CREATE TABLE IF NOT EXISTS telemetry.r17_rows(
 sha text PRIMARY KEY,source text,begin_tick bigint,end_tick bigint,begin_ns bigint,end_ns bigint,
 status text,before_state text,after_state text,row_a text,row_b text,error text,quality text,
 target_rpm integer,processed_rpm integer,output_pwm integer,upper_pwm integer,floor_pwm integer
);
CREATE TABLE IF NOT EXISTS telemetry.r17_log_positions(
 sha text PRIMARY KEY REFERENCES telemetry.r17_rows(sha),line_sha text NOT NULL
);
GRANT SELECT,INSERT ON telemetry.poll_receipts,telemetry.smart_records,telemetry.smart_links,
 telemetry.r17_rows,telemetry.r17_log_positions TO telemetry_ingest;
GRANT SELECT ON telemetry.poll_receipts,telemetry.smart_records,telemetry.smart_links,
 telemetry.smart_events,telemetry.r17_rows,telemetry.r17_log_positions TO telemetry_reader;
COMMIT;
