-- completeness: null or empty rate per required field against its limit (limits.yaml).
-- A field blanked to null or "" is caught here; a missing key is the schema check's finding.
WITH batch AS (
    SELECT event_type, payload
    FROM ${events_table}
    WHERE source = '${source}' AND dt = '${dt}' AND "$path" LIKE '%/batch=${batch_id}/%'
),
spec(event_type, column_name, limit_value) AS (
    VALUES
    ${completeness_blocks}
),
fields AS (
    SELECT s.event_type, s.column_name,
           count_if(json_extract_scalar(b.payload, '$.' || s.column_name) IS NULL
                    OR json_extract_scalar(b.payload, '$.' || s.column_name) = '') AS failing_rows,
           count(*) AS row_count,
           s.limit_value
    FROM batch b
    JOIN spec s ON s.event_type = b.event_type
    GROUP BY s.event_type, s.column_name, s.limit_value
)
SELECT
    'completeness' AS check_name,
    event_type,
    column_name,
    CASE WHEN null_rate > limit_value THEN 'block' ELSE 'pass' END AS severity,
    failing_rows,
    row_count,
    'null_rate' AS metric_name,
    null_rate AS metric_value,
    limit_value
FROM (
    SELECT event_type, column_name, failing_rows, row_count,
           CAST(failing_rows AS DOUBLE) / greatest(row_count, 1) AS null_rate,
           limit_value
    FROM fields
) f
WHERE row_count > 0
