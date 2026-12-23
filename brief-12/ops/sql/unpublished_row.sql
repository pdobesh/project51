-- unpublished_row: the last row of a removed batch (PLAN.md D17). It repeats what the log already
-- knows about the batch and changes only what the removal changed. rows_inserted and published_at
-- stay: they are facts about the publication. A repeat writes nothing, because the batch is then
-- already unpublished.
INSERT INTO ${batches_table} (
    batch_id, source, dt, s3_key, version_id, object_sha256, bytes, row_count,
    status, reason, stage, label, label_table, label_column, execution_name,
    landed_at, published_at, occurred_min, occurred_max,
    rows_inserted, rows_existing, rows_deleted, snapshot_before, snapshot_after,
    lock_acquired_at, lock_released_at, recorded_at
)
SELECT
    b.batch_id, b.source, b.dt, b.s3_key, b.version_id, b.object_sha256, b.bytes, b.row_count,
    'unpublished' AS status,
    ${reason_lit} AS reason,
    b.stage, b.label, b.label_table, b.label_column,
    '${execution_name}' AS execution_name,
    b.landed_at, b.published_at, b.occurred_min, b.occurred_max,
    b.rows_inserted, b.rows_existing,
    ${rows_deleted_lit} AS rows_deleted,
    ${snapshot_before_lit} AS snapshot_before,
    ${snapshot_after_lit} AS snapshot_after,
    ${lock_acquired_at_lit} AS lock_acquired_at,
    ${lock_released_at_lit} AS lock_released_at,
    CAST(current_timestamp AT TIME ZONE 'UTC' AS TIMESTAMP(6)) AS recorded_at
FROM ${status_view} b
WHERE b.batch_id = '${batch_id}' AND b.status <> 'unpublished'
