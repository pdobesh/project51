-- snapshot: the newest Iceberg snapshot of the published table and the one before it (PLAN.md
-- D12). SnapshotResult reads column 0 (after) and column 1 (before). The first commit of a table
-- has no "before": an empty string, never NULL, or the machine would die holding the lock.
SELECT
    coalesce(max(CASE WHEN rn = 1 THEN snapshot_id END), '') AS snapshot_after,
    coalesce(max(CASE WHEN rn = 2 THEN snapshot_id END), '') AS snapshot_before
FROM (
    SELECT CAST(snapshot_id AS VARCHAR) AS snapshot_id,
           row_number() OVER (ORDER BY committed_at DESC) AS rn
    FROM ${stg_snapshots_table}
) s
