-- Apply once before direct CPU ingest. No role escalation for runtime writer.
BEGIN;
SET LOCAL lock_timeout='5s';
ALTER TABLE telemetry.energy ADD COLUMN IF NOT EXISTS cores jsonb;
ALTER TABLE telemetry.energy ADD COLUMN IF NOT EXISTS reason_union numeric(20,0);
ALTER TABLE telemetry.mmio ADD COLUMN IF NOT EXISTS raw numeric(20,0);
ALTER TABLE telemetry.mmio ADD COLUMN IF NOT EXISTS unit numeric(20,0);
CREATE TABLE IF NOT EXISTS telemetry.cpu_batches (
  sha text PRIMARY KEY, segment text UNIQUE NOT NULL, status text NOT NULL,
  n integer NOT NULL CHECK (n BETWEEN 0 AND 121),
  CHECK ((status='unavailable' AND n=0) OR (status IN ('ok','partial') AND n>0))
);
GRANT SELECT, INSERT ON telemetry.cpu_batches TO telemetry_ingest;
GRANT SELECT ON telemetry.cpu_batches TO telemetry_reader;
COMMIT;
