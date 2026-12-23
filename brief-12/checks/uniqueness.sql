-- uniqueness: an event_id already published with a different content_sha256.
-- The same id with the same content is not a failure (the merge inserts nothing).
-- The join carries the batch's occurred_at range: the partition predicate on the published table.
WITH batch AS (
    SELECT event_id, content_sha256
    FROM ${events_table}
    WHERE source = '${source}' AND dt = '${dt}' AND "$path" LIKE '%/batch=${batch_id}/%'
),
joined AS (
    SELECT b.event_id,
           CASE WHEN s.event_id IS NOT NULL AND s.content_sha256 <> b.content_sha256 THEN 1 ELSE 0 END AS conflict
    FROM batch b
    LEFT JOIN ${stg_table} s
      ON s.event_id = b.event_id
     AND s.occurred_at BETWEEN CAST(from_iso8601_timestamp('${occurred_min}') AS TIMESTAMP)
                           AND CAST(from_iso8601_timestamp('${occurred_max}') AS TIMESTAMP)
)
SELECT
    'uniqueness' AS check_name,
    CAST(NULL AS VARCHAR) AS event_type,
    'event_id' AS column_name,
    CASE WHEN sum(conflict) > 0 THEN 'block' ELSE 'pass' END AS severity,
    sum(conflict) AS failing_rows,
    count(*) AS row_count,
    'conflicting_ids' AS metric_name,
    CAST(sum(conflict) AS DOUBLE) AS metric_value,
    CAST(0 AS DOUBLE) AS limit_value
FROM joined
