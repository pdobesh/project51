-- summary: what the audit found, one row. SummaryResult reads the columns by position:
-- 0 blocks, 1 warns, 2 failed_checks. None may be NULL: Athena leaves VarCharValue out for a NULL
-- and the state machine then dies on the missing path, past every Catch.
-- failed_checks is the only way the numbers reach the diagnoser: a JSON array of objects, block
-- rows first. The objects are built from a MAP because a ROW cast to JSON is an array in some
-- Trino versions. Numbers are JSON strings; a NULL is null.
SELECT
    coalesce(count_if(severity = 'block'), 0) AS blocks,
    coalesce(count_if(severity = 'warn'), 0) AS warns,
    coalesce(
        json_format(CAST(array_agg(finding ORDER BY rn) FILTER (WHERE rn <= ${max_findings}) AS JSON)),
        '[]'
    ) AS failed_checks
FROM (
    SELECT
        severity,
        row_number() OVER (
            ORDER BY CASE WHEN severity = 'block' THEN 0 ELSE 1 END,
                     check_name, event_type, column_name, metric_name
        ) AS rn,
        MAP(
            ARRAY['check_name', 'event_type', 'column_name', 'severity', 'failing_rows',
                  'row_count', 'metric_name', 'metric_value', 'limit_value'],
            ARRAY[check_name, event_type, column_name, severity, CAST(failing_rows AS VARCHAR),
                  CAST(row_count AS VARCHAR), metric_name, CAST(metric_value AS VARCHAR),
                  CAST(limit_value AS VARCHAR)]
        ) AS finding
    FROM ${dq_table}
    WHERE batch_id = '${batch_id}' AND source = '${source}' AND dt = '${dt}'
      AND severity IN ('block', 'warn')
) f
