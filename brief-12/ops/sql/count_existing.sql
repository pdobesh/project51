-- count_existing: how many of the batch's event_ids are published already (PLAN.md D12), within
-- the batch's occurred_at range, the partition predicate on the published table.
-- CountBeforeResult reads column 0.
SELECT count(*) AS existing
FROM ${stg_table} t
WHERE t.occurred_at BETWEEN ${occurred_from_lit} AND ${occurred_to_lit}
  AND t.event_id IN (
    SELECT event_id
    FROM ${events_table}
    WHERE source = '${source}' AND dt = '${dt}' AND "$path" LIKE '%/batch=${batch_id}/%'
  )
