-- unpublish_lookup: may this batch be removed, and between which times are its rows (PLAN.md D17)?
-- Always one row, no NULLs. removable is "true" for a published batch that inserted rows, and for a
-- batch in error, because an error after the merge leaves its rows public. A batch still on its way
-- is refused: its execution would write "published" after the removal. The times of the lock come
-- from here because no Lambda registers anything in this machine.
SELECT
    coalesce(max(status), '') AS status,
    CASE WHEN max(status) = 'error' OR (max(status) = 'published' AND max(rows_inserted) > 0)
         THEN 'true' ELSE 'false' END AS removable,
    coalesce(max(replace(CAST(occurred_min AS VARCHAR), ' ', 'T') || 'Z'), '') AS occurred_min,
    coalesce(max(replace(CAST(occurred_max AS VARCHAR), ' ', 'T') || 'Z'), '') AS occurred_max,
    CAST(CAST(to_unixtime(current_timestamp) AS BIGINT) AS VARCHAR) AS now_epoch,
    CAST(CAST(to_unixtime(current_timestamp) AS BIGINT) + ${lock_seconds} AS VARCHAR) AS lock_expires_at
FROM ${status_view}
WHERE batch_id = '${batch_id}'
