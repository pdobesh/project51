-- Migration 0001: the ops tables of Brief 12 (PLAN.md D5). Iceberg, created here and not by dbt.
-- Run by tools/migrate.py in workgroup rl-data-etl (the dbt-deploy step) or by the owner for the
-- skeleton. Idempotent: CREATE ... IF NOT EXISTS. One statement per block, separated by a line
-- that is exactly "-- ;".
--
-- Placeholders (Terraform syntax, filled by tools/migrate.py): ${lake_bucket}, ${ops_prefix}.
-- Column names avoid Trino reserved words (no "rows": row_count).

CREATE TABLE IF NOT EXISTS rl_ops.ops_batches (
  batch_id          string,
  source            string,
  dt                string,
  s3_key            string,
  version_id        string,
  object_sha256     string,
  bytes             bigint,
  row_count         bigint,
  status            string,
  reason            string,
  stage             string,
  label             string,
  label_table       string,
  label_column      string,
  execution_name    string,
  landed_at         timestamp,
  published_at      timestamp,
  occurred_min      timestamp,
  occurred_max      timestamp,
  rows_inserted     bigint,
  rows_existing     bigint,
  rows_deleted      bigint,
  snapshot_before   bigint,
  snapshot_after    bigint,
  lock_acquired_at  timestamp,
  lock_released_at  timestamp,
  recorded_at       timestamp
)
LOCATION 's3://${lake_bucket}/${ops_prefix}ops_batches/'
TBLPROPERTIES ('table_type' = 'ICEBERG', 'format' = 'parquet', 'write_compression' = 'zstd')
-- ;
CREATE TABLE IF NOT EXISTS rl_ops.ops_dq_results (
  batch_id            string,
  source              string,
  dt                  string,
  check_name          string,
  event_type          string,
  column_name         string,
  severity            string,
  failing_rows        bigint,
  row_count           bigint,
  metric_name         string,
  metric_value        double,
  limit_value         double,
  recorded_at         timestamp
)
LOCATION 's3://${lake_bucket}/${ops_prefix}ops_dq_results/'
TBLPROPERTIES ('table_type' = 'ICEBERG', 'format' = 'parquet', 'write_compression' = 'zstd')
-- ;
CREATE TABLE IF NOT EXISTS rl_ops.ops_quarantine (
  batch_id        string,
  source          string,
  dt              string,
  incoming_key    string,
  version_id      string,
  quarantine_key  string,
  stage           string,
  failed_checks   string,
  recorded_at     timestamp
)
LOCATION 's3://${lake_bucket}/${ops_prefix}ops_quarantine/'
TBLPROPERTIES ('table_type' = 'ICEBERG', 'format' = 'parquet', 'write_compression' = 'zstd')
-- ;
CREATE OR REPLACE VIEW rl_ops.v_batch_status AS
SELECT *
FROM (
  SELECT b.*, row_number() OVER (PARTITION BY batch_id ORDER BY recorded_at DESC) AS rn
  FROM rl_ops.ops_batches b
)
WHERE rn = 1
