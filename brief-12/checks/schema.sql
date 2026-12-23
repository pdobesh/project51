-- schema: a required field whose key is missing, or a numeric field whose value is not a number.
-- One block per (event type, field) from limits.yaml (schema.field.sql). Reads the batch in place.
WITH batch AS (
    SELECT event_type, payload
    FROM ${events_table}
    WHERE source = '${source}' AND dt = '${dt}' AND "$path" LIKE '%/batch=${batch_id}/%'
),
fields AS (
    ${schema_blocks}
)
SELECT
    'schema' AS check_name,
    event_type,
    column_name,
    CASE WHEN failing_rows > 0 THEN 'block' ELSE 'pass' END AS severity,
    failing_rows,
    row_count,
    metric_name,
    CAST(failing_rows AS DOUBLE) AS metric_value,
    CAST(0 AS DOUBLE) AS limit_value
FROM fields
WHERE row_count > 0
