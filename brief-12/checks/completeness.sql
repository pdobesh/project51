-- completeness: null or empty rate per required field against its limit (limits.yaml).
-- A field blanked to null or "" is caught here; a missing key is the schema check's finding.
WITH batch AS (
    SELECT event_type, payload
    FROM ${events_table}
    WHERE source = '${source}' AND dt = '${dt}' AND "$path" LIKE '%/batch=${batch_id}/%'
),
fields AS (
    ${completeness_blocks}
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
