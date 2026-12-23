-- status: one row of the append-only status log (PLAN.md D5). Every row repeats the identity of
-- the batch, because v_batch_status shows only the latest one. A *_lit placeholder is a complete
-- SQL literal or a typed NULL, so it is never put between quotes here.
INSERT INTO ${batches_table} (
    batch_id, source, dt, s3_key, version_id, object_sha256, bytes, row_count,
    status, reason, stage, label, label_table, label_column, execution_name,
    landed_at, published_at, occurred_min, occurred_max,
    rows_inserted, rows_existing, rows_deleted, snapshot_before, snapshot_after,
    lock_acquired_at, lock_released_at, recorded_at
)
SELECT
    '${batch_id}' AS batch_id,
    '${source}' AS source,
    '${dt}' AS dt,
    '${s3_key}' AS s3_key,
    ${version_id_lit} AS version_id,
    '${object_sha256}' AS object_sha256,
    ${bytes_lit} AS bytes,
    ${row_count_lit} AS row_count,
    '${status}' AS status,
    ${reason_lit} AS reason,
    ${stage_lit} AS stage,
    ${label_lit} AS label,
    ${label_table_lit} AS label_table,
    ${label_column_lit} AS label_column,
    '${execution_name}' AS execution_name,
    ${landed_at_lit} AS landed_at,
    ${published_at_lit} AS published_at,
    ${occurred_min_lit} AS occurred_min,
    ${occurred_max_lit} AS occurred_max,
    ${rows_inserted_lit} AS rows_inserted,
    ${rows_existing_lit} AS rows_existing,
    CAST(NULL AS BIGINT) AS rows_deleted,
    ${snapshot_before_lit} AS snapshot_before,
    ${snapshot_after_lit} AS snapshot_after,
    ${lock_acquired_at_lit} AS lock_acquired_at,
    ${lock_released_at_lit} AS lock_released_at,
    CAST(current_timestamp AT TIME ZONE 'UTC' AS TIMESTAMP(6)) AS recorded_at
