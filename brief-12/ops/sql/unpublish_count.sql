-- unpublish_count: rows of this batch in the published table, run before and after the DELETE
-- (PLAN.md D17). The occurred_at range is the partition predicate; it comes from the batch itself.
SELECT count(*) AS batch_rows
FROM ${stg_table}
WHERE batch_id = '${batch_id}'
  AND occurred_at BETWEEN ${occurred_from_lit} AND ${occurred_to_lit}
