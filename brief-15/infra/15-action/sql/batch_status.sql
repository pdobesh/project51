SELECT coalesce(max(status), 'unknown') AS status
FROM rl_ops.v_batch_status
WHERE batch_id = ?
