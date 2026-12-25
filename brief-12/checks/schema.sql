-- schema: a required field whose key is missing, or a numeric field whose value is not a number.
-- One row per (event type, field) from limits.yaml (schema.field.sql). Reads the batch in place and
-- once: Athena inlines a WITH clause at every reference, so one query block per field would not run.
WITH batch AS (
    SELECT event_type, payload
    FROM ${events_table}
    WHERE source = '${source}' AND dt = '${dt}' AND "$path" LIKE '%/batch=${batch_id}/%'
),
spec(event_type, column_name, is_numeric) AS (
    VALUES
    ${schema_blocks}
),
fields AS (
    SELECT s.event_type, s.column_name, m.metric_name,
           count_if(CASE WHEN m.metric_name = 'missing_rows'
                         THEN json_extract(b.payload, '$.' || s.column_name) IS NULL
                         ELSE s.is_numeric
                              AND json_extract_scalar(b.payload, '$.' || s.column_name) IS NOT NULL
                              AND TRY_CAST(json_extract_scalar(b.payload, '$.' || s.column_name) AS DOUBLE) IS NULL
                    END) AS failing_rows,
           count(*) AS row_count
    FROM batch b
    JOIN spec s ON s.event_type = b.event_type
    CROSS JOIN (VALUES ('missing_rows'), ('retyped_rows')) AS m(metric_name)
    GROUP BY s.event_type, s.column_name, m.metric_name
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
