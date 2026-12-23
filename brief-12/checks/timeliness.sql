-- timeliness: occurred_at against the landing time of the batch (not the clock).
--   future_rows  (block): later than landing + future_tolerance_seconds
--   too_old_rows (block): older than max_age_seconds
--   late_rows    (warn):  older than late_window_seconds and not too old
WITH batch AS (
    SELECT event_type,
           date_diff('second', from_iso8601_timestamp(occurred_at), from_iso8601_timestamp('${landed_at}')) AS age_seconds
    FROM ${events_table}
    WHERE source = '${source}' AND dt = '${dt}' AND "$path" LIKE '%/batch=${batch_id}/%'
),
agg AS (
    SELECT event_type,
           count(*) AS row_count,
           count_if(age_seconds < -${future_tolerance_seconds}) AS future_rows,
           count_if(age_seconds > ${max_age_seconds}) AS too_old_rows,
           count_if(age_seconds > ${late_window_seconds} AND age_seconds <= ${max_age_seconds}) AS late_rows
    FROM batch
    GROUP BY event_type
)
SELECT 'timeliness' AS check_name, event_type, 'occurred_at' AS column_name,
       CASE WHEN future_rows > 0 THEN 'block' ELSE 'pass' END AS severity,
       future_rows AS failing_rows, row_count, 'future_rows' AS metric_name,
       CAST(future_rows AS DOUBLE) AS metric_value, CAST(${future_tolerance_seconds} AS DOUBLE) AS limit_value
FROM agg
UNION ALL
SELECT 'timeliness', event_type, 'occurred_at',
       CASE WHEN too_old_rows > 0 THEN 'block' ELSE 'pass' END,
       too_old_rows, row_count, 'too_old_rows',
       CAST(too_old_rows AS DOUBLE), CAST(${max_age_seconds} AS DOUBLE)
FROM agg
UNION ALL
SELECT 'timeliness', event_type, 'occurred_at',
       CASE WHEN late_rows > 0 THEN 'warn' ELSE 'pass' END,
       late_rows, row_count, 'late_rows',
       CAST(late_rows AS DOUBLE), CAST(${late_window_seconds} AS DOUBLE)
FROM agg
