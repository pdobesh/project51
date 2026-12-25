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
-- Every median here is the middle value, or the mean of the two middle ones: the rows whose rank lies
-- in [n/2, n/2 + 1]. approx_percentile returns one of the values on Athena and would disagree.
hist_ranked AS (
    SELECT event_type, column_name, med, hrows,
           row_number() OVER (PARTITION BY event_type, column_name ORDER BY med) AS med_rank,
           row_number() OVER (PARTITION BY event_type, column_name ORDER BY hrows) AS rows_rank,
           count(*) OVER (PARTITION BY event_type, column_name) AS n
    FROM hist
),
hist_med AS (
    SELECT event_type, column_name,
           avg(CASE WHEN med_rank BETWEEN n / 2.0 AND n / 2.0 + 1 THEN med END) AS hmed,
           avg(CASE WHEN rows_rank BETWEEN n / 2.0 AND n / 2.0 + 1 THEN CAST(hrows AS DOUBLE) END) AS hrows_med,
           max(n) AS n
    FROM hist_ranked
    GROUP BY event_type, column_name
),
deviation AS (
    SELECT h.event_type, h.column_name, m.hmed, m.hrows_med, m.n, abs(h.med - m.hmed) AS dev,
           row_number() OVER (PARTITION BY h.event_type, h.column_name ORDER BY abs(h.med - m.hmed)) AS dev_rank
    FROM hist h
    JOIN hist_med m ON m.event_type = h.event_type AND m.column_name = h.column_name
),
hist_mad AS (
    SELECT event_type, column_name, hmed, hrows_med, n,
           avg(CASE WHEN dev_rank BETWEEN n / 2.0 AND n / 2.0 + 1 THEN dev END) AS mad
    FROM deviation
    GROUP BY event_type, column_name, hmed, hrows_med, n
),
spec(event_type, column_name) AS (
    VALUES
    ${distribution_blocks}
),
cur_values AS (
    SELECT s.event_type, s.column_name,
           TRY_CAST(json_extract_scalar(b.payload, '$.' || s.column_name) AS DOUBLE) AS v
    FROM batch b
    JOIN spec s ON s.event_type = b.event_type
),
cur_ranked AS (
    -- u is the value that takes part in the median; NULLs rank last
    SELECT event_type, column_name, v, ${median_input} AS u,
           row_number() OVER (PARTITION BY event_type, column_name ORDER BY ${median_input} NULLS LAST) AS u_rank,
           count(${median_input}) OVER (PARTITION BY event_type, column_name) AS u_count
    FROM cur_values
),
cur AS (
    SELECT event_type, column_name,
           -- values that are all left out give 0, no value at all gives NULL
           CASE WHEN count(v) > 0
                THEN coalesce(avg(CASE WHEN u_rank BETWEEN u_count / 2.0 AND u_count / 2.0 + 1 THEN u END),
                              CAST(0 AS DOUBLE))
           END AS bmed,
           count(*) AS row_count
    FROM cur_ranked
    GROUP BY event_type, column_name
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
                * sqrt(greatest(coalesce(h.hrows_med, c.row_count) / c.row_count, 1.0))) AS z${jump_column}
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
            WHEN abs(z) > ${z_limit}${jump_condition} THEN 'block'
            ELSE 'pass' END,
       CASE WHEN n >= ${min_history} AND abs(z) > ${z_limit}${jump_condition} THEN row_count ELSE 0 END,
       row_count,
       CASE WHEN n < ${min_history} THEN 'insufficient_history' ELSE 'robust_z' END,
       CASE WHEN n < ${min_history} THEN CAST(n AS DOUBLE) ELSE z END,
       CASE WHEN n < ${min_history} THEN CAST(${min_history} AS DOUBLE) ELSE CAST(${z_limit} AS DOUBLE) END
FROM scored
