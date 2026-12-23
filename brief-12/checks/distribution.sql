-- distribution: for every numeric field with a declared unit, the batch median (info row) and its
-- robust z-score against the medians of the last history_batches published batches of the same
-- source, read from the dq results table, not recomputed from the published table.
--   z = 0.6745 * (batch median - history median) / max(MAD, mad_floor)
--   |z| > z_limit -> block; fewer than min_history batches -> warn, insufficient_history.
WITH batch AS (
    SELECT event_type, payload
    FROM ${events_table}
    WHERE source = '${source}' AND dt = '${dt}' AND "$path" LIKE '%/batch=${batch_id}/%'
),
recent AS (
    SELECT batch_id
    FROM ${batches_table}
    WHERE source = '${source}' AND status = 'published' AND batch_id <> '${batch_id}'
    ORDER BY published_at DESC
    LIMIT ${history_batches}
),
hist AS (
    SELECT d.event_type, d.column_name, d.metric_value AS med, d.row_count AS hrows
    FROM ${dq_table} d
    JOIN recent r ON r.batch_id = d.batch_id
    WHERE d.check_name = 'distribution' AND d.metric_name = 'median' AND d.source = '${source}'
      AND d.metric_value IS NOT NULL
),
hist_med AS (
    SELECT event_type, column_name,
           approx_percentile(med, 0.5) AS hmed,
           approx_percentile(CAST(hrows AS DOUBLE), 0.5) AS hrows_med,
           count(*) AS n
    FROM hist
    GROUP BY event_type, column_name
),
hist_mad AS (
    SELECT h.event_type, h.column_name, m.hmed, m.hrows_med, m.n,
           approx_percentile(abs(h.med - m.hmed), 0.5) AS mad
    FROM hist h
    JOIN hist_med m ON m.event_type = h.event_type AND m.column_name = h.column_name
    GROUP BY h.event_type, h.column_name, m.hmed, m.hrows_med, m.n
),
cur AS (
    ${distribution_blocks}
),
scored AS (
    -- The history MAD is the spread of medians of batches of the usual size. A smaller batch's
    -- median wanders more by sampling alone (about 1/sqrt(rows)), so the MAD is widened by
    -- sqrt(usual rows / this batch's rows), never narrowed: a small batch is judged no more
    -- strictly than the history warrants.
    SELECT c.event_type, c.column_name, c.bmed, c.row_count,
           coalesce(h.n, 0) AS n,
           0.6745 * (c.bmed - h.hmed)
             / (greatest(coalesce(h.mad, 0), ${mad_floor})
                * sqrt(greatest(coalesce(h.hrows_med, c.row_count) / c.row_count, 1.0))) AS z
    FROM cur c
    LEFT JOIN hist_mad h ON h.event_type = c.event_type AND h.column_name = c.column_name
    WHERE c.row_count > 0
)
SELECT 'distribution' AS check_name, event_type, column_name, 'info' AS severity,
       0 AS failing_rows, row_count, 'median' AS metric_name,
       bmed AS metric_value, CAST(NULL AS DOUBLE) AS limit_value
FROM scored
UNION ALL
SELECT 'distribution', event_type, column_name,
       CASE WHEN n < ${min_history} THEN 'warn'
            WHEN abs(z) > ${z_limit} THEN 'block'
            ELSE 'pass' END,
       CASE WHEN n >= ${min_history} AND abs(z) > ${z_limit} THEN row_count ELSE 0 END,
       row_count,
       CASE WHEN n < ${min_history} THEN 'insufficient_history' ELSE 'robust_z' END,
       CASE WHEN n < ${min_history} THEN CAST(n AS DOUBLE) ELSE z END,
       CASE WHEN n < ${min_history} THEN CAST(${min_history} AS DOUBLE) ELSE CAST(${z_limit} AS DOUBLE) END
FROM scored
