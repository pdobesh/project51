INSERT INTO rl_ops.ops_actions
  (proposal_id, proposal_sha256, batch_id, action, status, proposed_at, requested_at, recorded_at,
   approved_run, requested_by, execution_name, detail)
SELECT n.proposal_id, n.proposal_sha256, n.batch_id, n.action, n.status, n.proposed_at, n.requested_at, n.recorded_at,
       n.approved_run, n.requested_by, n.execution_name, n.detail
FROM (
  SELECT ? AS proposal_id,
         ? AS proposal_sha256,
         ? AS batch_id,
         ? AS action,
         ? AS status,
         TRY(CAST(from_iso8601_timestamp(?) AT TIME ZONE 'UTC' AS timestamp(6))) AS proposed_at,
         TRY(CAST(from_iso8601_timestamp(?) AT TIME ZONE 'UTC' AS timestamp(6))) AS requested_at,
         CAST(current_timestamp AT TIME ZONE 'UTC' AS timestamp(6)) AS recorded_at,
         ? AS approved_run,
         ? AS requested_by,
         ? AS execution_name,
         ? AS detail
) n
WHERE NOT EXISTS (
  SELECT 1 FROM rl_ops.ops_actions a
  WHERE a.execution_name = n.execution_name AND a.status = n.status
)
