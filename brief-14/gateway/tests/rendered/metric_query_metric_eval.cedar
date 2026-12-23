permit (
  principal is AgentCore::IamEntity,
  action == AgentCore::Action::"metric___query_metric",
  resource == AgentCore::Gateway::"arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-data-tools-abcdefghij"
)
when {
  (
    principal.id == "arn:aws:sts::111122223333:assumed-role/rl-data-eval"
    || principal.id like "arn:aws:sts::111122223333:assumed-role/rl-data-eval/*"
  )
  && ["bad_rows_published", "batches_published", "cost_per_correct_task", "data_drill_runs", "data_drills_caught_at_expected_stage", "drill_runs", "drills_detected_within_limit", "eval_cost_usd", "median_detection_seconds", "median_ingest_lag_seconds", "median_recovery_seconds", "rows_published", "rule_label_correct_runs", "share_detected_within_limit", "synthetic_tool_call_ms", "tasks_correct_all", "tasks_correct_majority", "tasks_evaluated", "tool_calls"].contains(context.input.metric)
  && ["config", "day", "drill", "drill_case", "fault_class", "late", "source", "split", "tool", "week", "within_limit"].containsAll(context.input.dimensions)
  && context.input.limit >= 1
  && context.input.limit <= 50
};
