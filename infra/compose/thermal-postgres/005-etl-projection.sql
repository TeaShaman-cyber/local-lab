BEGIN;
SET LOCAL lock_timeout='5s';
CREATE TABLE IF NOT EXISTS telemetry.acpi_reports(
 sha text PRIMARY KEY REFERENCES telemetry.capture_batches(sha),
 schema_version integer NOT NULL CHECK(schema_version=1),
 report jsonb NOT NULL CHECK(jsonb_typeof(report)='object' AND report->>'sha'=sha)
);
GRANT SELECT,INSERT ON telemetry.acpi_reports TO telemetry_ingest;
GRANT SELECT ON telemetry.acpi_reports TO telemetry_reader;
COMMIT;
