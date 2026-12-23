-- freshness_result: record a stale source as a finding (PLAN.md D14). It belongs to no batch, so
-- batch_id is NULL and no rows were counted. dt is the UTC day the run judged by; recorded_at is
-- the moment of writing, as in every other row, because the drills take the detection time from it.
INSERT INTO ${dq_table} (
    batch_id, source, dt, check_name, event_type, column_name, severity,
    failing_rows, row_count, metric_name, metric_value, limit_value,
    recorded_at
)
SELECT
    CAST(NULL AS VARCHAR) AS batch_id,
    '${source}' AS source,
    '${dt}' AS dt,
    'freshness' AS check_name,
    CAST(NULL AS VARCHAR) AS event_type,
    '${source}' AS column_name,
    'warn' AS severity,
    0 AS failing_rows,
    0 AS row_count,
    'age_seconds' AS metric_name,
    CAST(${age_seconds} AS DOUBLE) AS metric_value,
    CAST(${window_seconds} AS DOUBLE) AS limit_value,
    CAST(current_timestamp AT TIME ZONE 'UTC' AS TIMESTAMP(6)) AS recorded_at
