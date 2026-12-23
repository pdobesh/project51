-- merge: publish the batch (PLAN.md D12). Insert only, keyed on event_id, so a repeat after a
-- timeout inserts nothing. The occurred_at range in ON is the partition predicate: without it the
-- MERGE scans the whole published table. The column list comes from STG_COLUMNS in render_sql.py.
MERGE INTO ${stg_table} t
USING (
    SELECT
        ${stg_select}
    FROM ${events_table}
    WHERE source = '${source}' AND dt = '${dt}' AND "$path" LIKE '%/batch=${batch_id}/%'
) s
ON t.event_id = s.event_id
   AND t.occurred_at BETWEEN ${occurred_from_lit} AND ${occurred_to_lit}
WHEN NOT MATCHED THEN INSERT (${stg_columns})
VALUES (${stg_values})
