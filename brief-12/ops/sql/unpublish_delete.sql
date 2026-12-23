-- unpublish_delete: remove one published batch (PLAN.md D17). The only DELETE of the pipeline; it
-- runs under the lock of the published table. A repeat removes nothing.
DELETE FROM ${stg_table}
WHERE batch_id = '${batch_id}'
  AND occurred_at BETWEEN ${occurred_from_lit} AND ${occurred_to_lit}
