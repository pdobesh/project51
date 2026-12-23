-- check: compute one audit check and record its rows in the same query (PLAN.md D9).
-- ${check_select} is checks/<name>.sql as rendered by ops/render_check.py.
INSERT INTO ${dq_table} (
    batch_id, source, dt, check_name, event_type, column_name, severity,
    failing_rows, row_count, metric_name, metric_value, limit_value,
    recorded_at
)
SELECT
    '${batch_id}' AS batch_id,
    '${source}' AS source,
    '${dt}' AS dt,
    c.check_name,
    c.event_type,
    c.column_name,
    c.severity,
    c.failing_rows,
    c.row_count,
    c.metric_name,
    c.metric_value,
    c.limit_value,
    CAST(current_timestamp AT TIME ZONE 'UTC' AS TIMESTAMP(6)) AS recorded_at
FROM (
${check_select}
) c
