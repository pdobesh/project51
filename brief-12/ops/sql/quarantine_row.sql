-- quarantine_row: one row per quarantined batch (PLAN.md D13). Written before the diagnoser runs,
-- so it holds the evidence only; the label is in the quarantined row of ops_batches.
INSERT INTO ${quarantine_table} (
    batch_id, source, dt, incoming_key, version_id, quarantine_key, stage, failed_checks,
    recorded_at
)
SELECT
    '${batch_id}' AS batch_id,
    '${source}' AS source,
    '${dt}' AS dt,
    '${s3_key}' AS incoming_key,
    ${version_id_lit} AS version_id,
    '${quarantine_key}' AS quarantine_key,
    ${stage_lit} AS stage,
    ${failed_checks_lit} AS failed_checks,
    CAST(current_timestamp AT TIME ZONE 'UTC' AS TIMESTAMP(6)) AS recorded_at
