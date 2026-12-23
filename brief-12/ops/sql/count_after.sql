-- count_after: published rows carrying the batch's event_ids after the merge, and whether that is
-- the batch's row count (PLAN.md D12). CountAfterResult reads column 0 and column 1; only the
-- string "true" continues. A row lost or published twice makes it "false".
SELECT
    count(*) AS rows_after,
    CASE WHEN count(*) = ${row_count} THEN 'true' ELSE 'false' END AS rows_match
FROM ${stg_table} t
WHERE t.occurred_at BETWEEN ${occurred_from_lit} AND ${occurred_to_lit}
  AND t.event_id IN (
    SELECT event_id
    FROM ${events_table}
    WHERE source = '${source}' AND dt = '${dt}' AND "$path" LIKE '%/batch=${batch_id}/%'
  )
