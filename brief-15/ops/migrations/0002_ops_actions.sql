-- Migration 0002: the log of the approved actions (docs/interfaces.md, section 9; PLAN.md, B5). Append-only, one row per
-- transition: started, then succeeded, refused or failed. Only the state machine rl-data-action writes it.
-- Run by Brief 12's tools/migrate.py with --dir for both folders. The number belongs to one series for the whole
-- repository: 0001 is Brief 12's. Idempotent. Placeholders, filled by migrate.py: ${lake_bucket}, ${ops_prefix}.

CREATE TABLE IF NOT EXISTS rl_ops.ops_actions (
  proposal_id      string,
  proposal_sha256  string,
  batch_id         string,
  action           string,
  status           string,
  proposed_at      timestamp,
  requested_at     timestamp,
  recorded_at      timestamp,
  approved_run     string,
  requested_by     string,
  execution_name   string,
  detail           string
)
LOCATION 's3://${lake_bucket}/${ops_prefix}ops_actions/'
TBLPROPERTIES ('table_type' = 'ICEBERG', 'format' = 'parquet', 'write_compression' = 'zstd')
