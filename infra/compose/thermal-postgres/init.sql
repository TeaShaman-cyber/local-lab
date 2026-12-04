\set ON_ERROR_STOP on
\set reader_password `cat /run/secrets/reader_password`
BEGIN;
CREATE SCHEMA telemetry;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE ROLE telemetry_ingest LOGIN;
CREATE ROLE telemetry_reader LOGIN PASSWORD :'reader_password';
ALTER ROLE telemetry_reader SET default_transaction_read_only TO on;
ALTER ROLE telemetry_reader SET statement_timeout TO '30s';
CREATE TABLE telemetry.esif (
 capture text NOT NULL, seq bigint NOT NULL, start_ms bigint NOT NULL,
 end_ms bigint NOT NULL, source_time_ms bigint,
 esif_status text NOT NULL, thm0_status text NOT NULL,
 d0 bigint,d1 bigint,d2 bigint,d3 bigint,d4 bigint,d5 bigint,d6 bigint,d7 bigint,
 thm0_dk bigint, PRIMARY KEY(capture,seq),
 CHECK (start_ms<=end_ms), CHECK (esif_status IN ('ok','unavailable')),
 CHECK (thm0_status IN ('ok','unavailable'))
);
CREATE INDEX ON telemetry.esif(start_ms);
CREATE TABLE telemetry.polls (
 run_id text NOT NULL, seq bigint NOT NULL, wall_ns bigint NOT NULL,
 ok bigint,dispatch bigint,begin_ms bigint,end_ms bigint,handler bigint,
 now bigint,epoch bigint,poll_epoch bigint,ordered bigint,mode bigint,level bigint,ack bigint,
 ec_max bigint,ta bigint,ra bigint,tb bigint,rb bigint,rpm_a bigint,lo_a bigint,hi_a bigint,
 rpm_b bigint,lo_b bigint,hi_b bigint,cpu_valid bigint,cpu_time bigint,
 package bigint,hottest bigint,command_ok bigint,post_level bigint,post_pending bigint,
 PRIMARY KEY(run_id,seq)
);
CREATE INDEX ON telemetry.polls(wall_ns);
CREATE TABLE telemetry.energy (
 batch_sha text NOT NULL,sample_index integer NOT NULL,start_ns bigint,end_ns bigint,
 start_tick bigint,end_tick bigint,package jsonb,pl1_active boolean,pl2_active boolean,
 thermal_active boolean,prochot_active boolean,pl1_w double precision,pl2_w double precision,
 pl1_enabled boolean,pl2_enabled boolean,PRIMARY KEY(batch_sha,sample_index)
);
CREATE INDEX ON telemetry.energy(end_ns);
CREATE TABLE telemetry.mmio (
 batch_sha text NOT NULL,sample_index integer NOT NULL,status text,start_ns bigint,end_ns bigint,
 start_tick bigint,end_tick bigint,pl1_w double precision,pl2_w double precision,
 pl1_enabled boolean,pl2_enabled boolean,locked boolean,PRIMARY KEY(batch_sha,sample_index)
);
CREATE INDEX ON telemetry.mmio(end_ns);
GRANT USAGE ON SCHEMA telemetry TO telemetry_ingest, telemetry_reader;
GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA telemetry TO telemetry_ingest;
GRANT SELECT ON ALL TABLES IN SCHEMA telemetry TO telemetry_reader;
COMMIT;
